"""Camera marker observations only. Never infer stock, reservations or actions."""
import time

TOPIC = 'vision/markers/N02'
SHELVES = TOPIC + '/shelves'
SLOTS = (5, 6, 7, 8)
PRODUCTS = (30, 31, 32, 33)
TTL = 3.0


def empty(state):
    return dict(shelf_id='N02', state=state, fps=None, slots=[], counts=[])


def _valid_number(value, maximum):
    return type(value) in (int, float) and 0 <= value <= maximum


def parse(data):
    products = isinstance(data, dict) and data.get('mode') == 'products'
    keys = {'shelf_id', 'captured_at', 'online', 'fps', 'markers'}
    if products:
        keys.add('mode')
    if (not isinstance(data, dict)
            or set(data) != keys
            or data['shelf_id'] != 'N02' or type(data['online']) is not bool
            or not _valid_number(data['captured_at'], 10**11)
            or (data['fps'] is not None and not _valid_number(data['fps'], 1000))
            or not isinstance(data['markers'], list) or len(data['markers']) > 64):
        raise ValueError('bad camera frame')
    if not data['online']:
        if data['markers'] or data['fps'] is not None:
            raise ValueError('offline markers')
        return empty('offline')
    by_id = {i: [] for i in (range(50) if products else SLOTS + PRODUCTS)}
    for m in data['markers']:
        if (not isinstance(m, dict) or set(m) != {'id', 'px'}
                or type(m['id']) is not int or m['id'] not in by_id
                or (m['px'] is not None and not _valid_number(m['px'], 65535))):
            raise ValueError('bad marker')
        by_id[m['id']].append(m['px'])

    def slot(hits):
        if not hits:
            return 'missing'
        if len(hits) > 1:
            return 'duplicate'
        if hits[0] is None:
            return 'unknown'
        return 'ok' if hits[0] >= 40 else 'small'

    if products:
        # N02 identifies the existing camera channel, not a physical shelf assignment.
        return dict(shelf_id='N02', state='live', mode='products', fps=data['fps'], captured_at=data['captured_at'],
                    slots=['unknown'] * 4, counts=[len(by_id[i]) for i in PRODUCTS])
    return dict(shelf_id='N02', state='live', fps=data['fps'],
                slots=[slot(by_id[i]) for i in SLOTS],
                counts=[len(by_id[i]) for i in PRODUCTS])


class Camera:
    """All calls are serialized by the parent MQTT service lock."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.ready = False
        self.shelves_ready = False
        self.frame = empty('waiting')
        self.deadline = None

    def update_shelves(self, data):
        """Join only the matching product frame. Never infer slot occupancy."""
        if (not isinstance(data, dict) or set(data) != {'captured_at', 'online', 'ids'}
                or data['online'] is not True
                or not _valid_number(data['captured_at'], 10**11)
                or not isinstance(data['ids'], list) or len(data['ids']) > 64
                or not all(type(i) is int and 1 <= i <= 24 for i in data['ids'])):
            raise ValueError('bad shelf marker observation')
        if (self.shelves_ready and self.snapshot().get('mode') == 'products'
                and self.frame['captured_at'] == data['captured_at']):
            self.frame['shelf_marker_ids'] = sorted(data['ids'])

    def update(self, data):
        frame = parse(data)
        age = time.time() - data['captured_at']
        if not -1 <= age <= TTL:
            self.frame = empty('stale')
            self.deadline = None
            return
        self.frame = frame
        self.deadline = time.monotonic() + TTL - max(0, age)

    def snapshot(self):
        if not self.ready:
            return empty('disconnected')
        if self.deadline is not None and time.monotonic() > self.deadline:
            return empty('stale')
        return self.frame
