"""Per-speaker Bridge DSP. All inputs are stereo 48 kHz signed 16-bit."""
import json
from dataclasses import dataclass
from pathlib import Path
import av
from receiver import AIRPLAY_FRAME_MS, LOCAL
from cast_quality import TIMINGS
from aiosber.audio.stream import AudioStream

BANDS = (60, 150, 400, 1000, 2500, 6000, 14000)
PREFERENCES = LOCAL / 'rooms.json'


@dataclass(frozen=True)
class Mix:
    volume: int = 100
    bands: tuple = (0,) * len(BANDS)

    def __post_init__(self):
        if (type(self.volume) is not int or not 0 <= self.volume <= 100
                or len(self.bands) != len(BANDS)
                or any(type(x) is not int or abs(x) > 9 for x in self.bands)):
            raise ValueError('mix')


class Room:
    def __init__(self, label='', volume=100, bands=Mix.bands, airBitrate=64, airLatency='stable', autoRemote=True):
        if not isinstance(label, str) or len(label) > 48:
            raise ValueError('room')
        if type(airBitrate) is not int or airBitrate not in AIRPLAY_FRAME_MS:
            raise ValueError('airBitrate')
        self.air_bitrate = airBitrate
        if not isinstance(airLatency,str) or airLatency not in TIMINGS:
            raise ValueError('airLatency')
        if type(autoRemote) is not bool:
            raise ValueError('autoRemote')
        self.auto_remote = autoRemote
        self.air_latency = airLatency
        self.label = label.strip()
        self.mix = Mix(volume, tuple(bands))

    def settings(self):
        return dict(label=self.label, volume=self.mix.volume, bands=self.mix.bands,
                    airBitrate=self.air_bitrate, airLatency=self.air_latency, autoRemote=self.auto_remote)


def read_rooms(path=PREFERENCES):
    try:
        data = json.loads(path.read_text())
        return {key: Room(**value) for key, value in data.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save_rooms(rooms, path=PREFERENCES):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps({k: r.settings() for k, r in rooms.items()}, ensure_ascii=False))
    temp.replace(path)


class Equalizer:
    def __init__(self, room):
        self.room = room
        self.mix = self.graph = None

    @staticmethod
    def build(mix):
        if mix == Mix():
            return None
        graph = av.filter.Graph()
        nodes = [graph.add_abuffer(sample_rate=48000, format='s16', layout='stereo'),
                 graph.add('aformat', 'sample_fmts=fltp')]
        for freq, gain in zip(BANDS, mix.bands):
            if gain:
                nodes.append(graph.add('equalizer', f'f={freq}:t=o:w=1:g={gain}'))
        # Leave headroom for boosts before converting float samples back to int16.
        scale = mix.volume / 100 * 10 ** (-max(0, *mix.bands) / 20)
        nodes += [graph.add('volume', f'volume={scale}'), graph.add('aformat', 'sample_fmts=s16'),
                  graph.add('abuffersink')]
        graph.link_nodes(*nodes)
        graph.configure()
        return graph

    def apply(self, frame):
        current = self.room.mix
        if self.mix != current:
            self.graph = self.build(current)
            self.mix = current
        if self.graph is None:
            return frame
        self.graph.push(frame)
        return self.graph.pull()

    async def stream(self, blocks):
        async for block in blocks:
            frame = av.AudioFrame(format='s16', layout='stereo', samples=960)
            frame.sample_rate = 48000
            frame.planes[0].update(block)
            yield bytes(self.apply(frame).planes[0])[:3840]


class MusicFile(AudioStream):
    """Reuse the pinned aiosber decoder's bounded worker and file allowlist."""
    def __init__(self, source, room):
        super().__init__(source)
        self.eq = Equalizer(room)

    def _emit(self, encoder, frame):
        super()._emit(encoder, self.eq.apply(frame) if frame is not None else None)
