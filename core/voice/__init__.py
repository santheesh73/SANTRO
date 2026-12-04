"""Santro's voice process (``python -m voice``): microphone → VAD → wake word → speech-to-text,
and text-to-speech → speaker with barge-in. It talks to the core over ZeroMQ on 127.0.0.1
(:mod:`voice.ipc`) and never touches the network otherwise.

Heavy dependencies (numpy, onnxruntime, faster-whisper, TTS engines, sounddevice) come from the
``voice`` extra and are imported only where needed, so the protocol module stays importable by
the core.
"""

__version__ = "0.1.0"
