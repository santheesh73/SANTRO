"""Training a custom wake word ("hey santro") the openWakeWord way, without torch.

Piper speaks the phrase in many voices and speeds; negatives are near-miss phrases, ordinary
speech, noise and cut-off positives. Everything is augmented (gain, background noise, reverb,
timing), turned into openWakeWord embeddings with the same front end the live detector uses,
and a small MLP is trained in numpy and exported to ONNX. See ``models/wakeword/README.md``.

Needs the ``voice`` and ``wakeword`` extras (``onnx`` for the export).
"""
