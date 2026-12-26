#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "obsws-python>=1.8,<2", "websocket-client>=1.8,<2",
#   "ultralytics>=8.3,<9", "torch>=2", "pillow>=10", "numpy>=1.26",
# ]
# ///
"""Select the best OBS camera view using local person detection."""

import argparse
import base64
import getpass
import io
import json
import logging
import math
import os
import sys
import time
import tomllib
from pathlib import Path

from autocam_dock import Roster, start_dock

log = logging.getLogger('autocam')


def load_config(path):
    with path.open('rb') as f:
        cfg = tomllib.load(f)
    cams = cfg['camera']
    if not isinstance(cams, list) or not cams:
        raise ValueError('Add at least one [[camera]] entry')
    scenes = set()
    for cam in cams:
        for key in ('scene', 'source'):
            if not isinstance(cam.get(key), str) or not cam[key].strip():
                raise ValueError(f'Each camera needs a {key} name')
        if cam['scene'] in scenes:
            raise ValueError('Each camera must have a distinct scene')
        scenes.add(cam['scene'])
    cfg.setdefault('dock', {}).setdefault('port', 17863)
    for section in ('obs', 'dock'):
        port = cfg[section]['port']
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError(f'Invalid {section} port')
    if not cfg['obs']['host'] or cfg['obs']['port'] == cfg['dock']['port']:
        raise ValueError('Check the OBS host and choose distinct OBS and dock ports')
    d, s = cfg['detect'], cfg['switching']
    if not d['model'] or type(d['width']) is not int or d['width'] <= 0:
        raise ValueError('Set a model and a positive screenshot width')
    if not 0 <= d['confidence'] <= 1 or not math.isfinite(d['interval']) or d['interval'] <= 0:
        raise ValueError('Use confidence between 0 and 1 and a positive interval')
    if any(not math.isfinite(s[k]) or s[k] < 0 for k in ('confirm', 'min_hold', 'idle_after')):
        raise ValueError('Switch timing values must be non-negative')
    if not math.isfinite(s['margin']) or s['margin'] < 1 or not isinstance(s['idle_scene'], str):
        raise ValueError('Use a margin of at least 1 and a string for idle_scene')
    return cfg


def person_score(box, confidence, width, height):
    """Favor large, centered people; penalize horizontal edge clipping."""
    x1, y1, x2, y2 = box
    area = max(0, x2 - x1) * max(0, y2 - y1) / (width * height)
    center = 1 - abs((x1 + x2) / (2 * width) - 0.5)
    cut = 0.8 if x1 < 2 or x2 > width - 2 else 1.0
    return math.sqrt(area) * confidence * center * cut


def make_detector(settings):
    import torch
    from PIL import Image
    from ultralytics import YOLO

    device = 'mps' if torch.backends.mps.is_available() else 'cpu'
    model = YOLO(settings['model'])
    log.info('Detecting people on %s', device)

    def detect(data_url):
        data = base64.b64decode(data_url.split(',', 1)[1])
        with Image.open(io.BytesIO(data)) as image:
            frame = image.convert('RGB')
        result = model(frame, classes=[0], conf=settings['confidence'], device=device, verbose=False)[0]
        boxes = zip(result.boxes.xyxy.tolist(), result.boxes.conf.tolist())
        return max((person_score(box, conf, *frame.size) for box, conf in boxes), default=0.0)

    return detect


class Director:
    """Switch timing uses a monotonic clock. Manual cuts reset pending decisions."""

    def __init__(self, settings):
        self.settings = settings
        self.last_switch = -math.inf
        self.context = None
        self.candidate = None

    def choose(self, scores, current, revision, now):
        s = self.settings
        if self.context != (current, revision):
            self.context = (current, revision)
            self.candidate = None
            self.last_seen = now
        if not scores:
            self.candidate = None
            return None
        best = max(scores, key=scores.get)
        target = None
        if scores[best] > 0:
            self.last_seen = now
            if best != current and scores[best] > scores.get(current, 0.0) * s['margin']:
                if self.candidate != best:
                    self.candidate, self.since = best, now
                if now - self.since >= s['confirm']:
                    target = best
            else:
                self.candidate = None
        else:
            self.candidate = None
            if s['idle_scene'] and current != s['idle_scene'] and now - self.last_seen >= s['idle_after']:
                target = s['idle_scene']
        if now - self.last_switch >= s['min_hold']:
            return target
        return None


def monitor(client, cfg, roster, detect):
    from obsws_python.error import OBSSDKRequestError

    director = Director(cfg['switching'])
    settings = cfg['detect']
    while True:
        start = time.monotonic()
        current = client.get_current_program_scene().scene_name
        roster.current = current
        revision, disabled = roster.snapshot()
        scores = {}
        for cam in cfg['camera']:
            if cam['scene'] in disabled:
                continue
            try:
                shot = client.get_source_screenshot(cam['source'], 'jpg', settings['width'], None, 70)
            except OBSSDKRequestError as exc:
                if exc.code == 207:  # OBS starting or shutting down
                    raise
                log.warning('Screenshot unavailable for %s (OBS %s)', cam['scene'], exc.code)
                continue
            try:
                scores[cam['scene']] = detect(shot.image_data)
            except (ValueError, IndexError, OSError, RuntimeError) as exc:
                log.warning('Detection failed for %s (%s)', cam['scene'], type(exc).__name__)
        if revision != roster.snapshot()[0]:
            continue
        now = time.monotonic()
        log.debug('Program: %s; scores: %s', current, scores)
        target = director.choose(scores, current, revision, now)
        if target and roster.switch(revision, target, client.set_current_program_scene):
            director.last_switch = time.monotonic()
            log.info('Switched to %s', target)
        time.sleep(max(0, settings['interval'] - (time.monotonic() - start)))


def run(cfg, roster):
    import obsws_python as obs
    from obsws_python.error import OBSSDKError
    from websocket import WebSocketException

    connection = dict(cfg['obs'])
    password = os.getenv('OBS_WEBSOCKET_PASSWORD') or connection.get('password')
    if not password and sys.stdin.isatty():
        password = getpass.getpass('OBS WebSocket password: ')
    if not password:
        raise SystemExit('Set OBS_WEBSOCKET_PASSWORD or run in a terminal to enter it privately.')
    connection['password'] = password
    detect = make_detector(cfg['detect'])
    server = start_dock(roster, cfg['dock']['port'])
    log.info('OBS custom dock: http://127.0.0.1:%d/', server.server_port)
    try:
        while True:
            try:
                with obs.ReqClient(**connection, timeout=5) as client:
                    log.info('Connected to OBS; %d cameras configured', len(cfg['camera']))
                    monitor(client, cfg, roster, detect)
            except (WebSocketException, OSError, json.JSONDecodeError, OBSSDKError) as exc:
                roster.current = None
                log.warning('OBS unavailable (%s); retrying in 3s', type(exc).__name__)
                time.sleep(3)
    finally:
        server.shutdown()
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', nargs='?', type=Path, default=Path(__file__).with_name('config.toml'))
    parser.add_argument('--check', action='store_true', help='validate settings offline and exit')
    parser.add_argument('--verbose', action='store_true', help='log scene names and scores every round')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    logging.getLogger('obsws_python').setLevel(logging.CRITICAL)
    if args.verbose:
        log.setLevel(logging.DEBUG)
    try:
        cfg = load_config(args.config)
        roster = Roster(cfg['camera'], args.config.with_suffix('.roster.json'))
    except FileNotFoundError:
        parser.error('No configuration found. Copy config.example.toml to config.toml first.')
    except (KeyError, ValueError, TypeError, AttributeError, OSError) as exc:
        parser.error(f'Check the configuration and roster files ({type(exc).__name__}).')
    if args.check:
        print(f'Configuration OK: {len(cfg["camera"])} cameras')
        return
    try:
        run(cfg, roster)
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
