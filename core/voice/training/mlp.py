"""The wake-word classifier: 16 × 96 embeddings → MLP → probability, trained in numpy and
exported to the ONNX shape the live detector loads (input ``[batch, 16, 96]`` → ``[batch, 1]``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import numpy.typing as npt

Float = npt.NDArray[np.float32]

N_FRAMES = 16
N_FEATURES = 96


def _sigmoid(z: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    return np.asarray(1.0 / (1.0 + np.exp(-np.clip(z, -40, 40))), dtype=np.float64)


@dataclass
class TrainReport:
    steps: int
    final_loss: float
    history: list[float] = field(default_factory=list)


class WakeMLP:
    """Flatten → Dense(h) → ReLU → Dense(h) → ReLU → Dense(1) → Sigmoid."""

    def __init__(self, hidden: int = 128, seed: int = 0) -> None:
        rng = np.random.default_rng(seed)
        n_in = N_FRAMES * N_FEATURES

        def he(fan_in: int, fan_out: int) -> npt.NDArray[np.float64]:
            scale = np.sqrt(2.0 / fan_in)
            return np.asarray(rng.standard_normal((fan_in, fan_out)) * scale, dtype=np.float64)

        self.params: dict[str, npt.NDArray[np.float64]] = {
            "w1": he(n_in, hidden),
            "b1": np.zeros(hidden),
            "w2": he(hidden, hidden),
            "b2": np.zeros(hidden),
            "w3": he(hidden, 1) * 0.1,
            "b3": np.zeros(1),
        }

    # -- inference ---------------------------------------------------------------------

    def _forward(
        self, x: npt.NDArray[np.float64]
    ) -> tuple[npt.NDArray[np.float64], dict[str, npt.NDArray[np.float64]]]:
        p = self.params
        a0 = x.reshape(len(x), -1)
        z1 = a0 @ p["w1"] + p["b1"]
        a1 = np.maximum(z1, 0)
        z2 = a1 @ p["w2"] + p["b2"]
        a2 = np.maximum(z2, 0)
        z3 = a2 @ p["w3"] + p["b3"]
        return z3[:, 0], {"a0": a0, "z1": z1, "a1": a1, "z2": z2, "a2": a2}

    def predict(self, x: Float) -> npt.NDArray[np.float64]:
        logits, _ = self._forward(x.astype(np.float64))
        return _sigmoid(logits)

    # -- training ----------------------------------------------------------------------

    def fit(
        self,
        x: Float,
        y: npt.NDArray[np.float64],
        *,
        steps: int,
        batch: int = 256,
        lr: float = 1e-3,
        weight_decay: float = 1e-4,
        negative_weight: float = 3.0,
        seed: int = 0,
        log: Callable[[str], object] | None = None,
    ) -> TrainReport:
        """Adam on weighted binary cross-entropy with balanced batches (half positives)."""
        rng = np.random.default_rng(seed)
        pos = np.flatnonzero(y > 0.5)
        neg = np.flatnonzero(y <= 0.5)
        if len(pos) == 0 or len(neg) == 0:
            raise ValueError("training needs both positive and negative examples")
        m = {k: np.zeros_like(v) for k, v in self.params.items()}
        v = {k: np.zeros_like(val) for k, val in self.params.items()}
        beta1, beta2, eps = 0.9, 0.999, 1e-8
        history: list[float] = []
        loss = 0.0
        for step in range(1, steps + 1):
            idx = np.concatenate([rng.choice(pos, batch // 2), rng.choice(neg, batch - batch // 2)])
            xb = x[idx].astype(np.float64)
            yb = y[idx]
            weights = np.where(yb > 0.5, 1.0, negative_weight)
            logits, cache = self._forward(xb)
            prob = _sigmoid(logits)
            loss = float(
                np.mean(weights * -(yb * np.log(prob + 1e-9) + (1 - yb) * np.log(1 - prob + 1e-9)))
            )
            d3 = (weights * (prob - yb) / len(yb))[:, None]
            p = self.params
            grads = {
                "w3": cache["a2"].T @ d3,
                "b3": d3.sum(axis=0),
            }
            d2 = (d3 @ p["w3"].T) * (cache["z2"] > 0)
            grads["w2"] = cache["a1"].T @ d2
            grads["b2"] = d2.sum(axis=0)
            d1 = (d2 @ p["w2"].T) * (cache["z1"] > 0)
            grads["w1"] = cache["a0"].T @ d1
            grads["b1"] = d1.sum(axis=0)
            schedule = lr * min(1.0, step / 100) * (0.5 * (1 + np.cos(np.pi * step / steps)))
            for key, grad in grads.items():
                if key.startswith("w"):
                    grad = grad + weight_decay * p[key]
                m[key] = beta1 * m[key] + (1 - beta1) * grad
                v[key] = beta2 * v[key] + (1 - beta2) * grad**2
                m_hat = m[key] / (1 - beta1**step)
                v_hat = v[key] / (1 - beta2**step)
                p[key] -= schedule * m_hat / (np.sqrt(v_hat) + eps)
            if step % max(1, steps // 20) == 0 or step == steps:
                history.append(round(loss, 5))
                if log is not None:
                    log(f"  step {step}/{steps}  loss {loss:.4f}")
        return TrainReport(steps=steps, final_loss=loss, history=history)

    # -- export ------------------------------------------------------------------------

    def export_onnx(self, path: Path) -> None:
        """Write the model as ONNX (opset 13): ``input`` [batch,16,96] → ``score`` [batch,1]."""
        import onnx
        from onnx import TensorProto, helper, numpy_helper

        p = {k: val.astype(np.float32) for k, val in self.params.items()}
        initializers = [
            numpy_helper.from_array(p["w1"], "w1"),
            numpy_helper.from_array(p["b1"], "b1"),
            numpy_helper.from_array(p["w2"], "w2"),
            numpy_helper.from_array(p["b2"], "b2"),
            numpy_helper.from_array(p["w3"], "w3"),
            numpy_helper.from_array(p["b3"], "b3"),
        ]
        nodes = [
            helper.make_node("Flatten", ["input"], ["flat"], axis=1),
            helper.make_node("Gemm", ["flat", "w1", "b1"], ["z1"]),
            helper.make_node("Relu", ["z1"], ["a1"]),
            helper.make_node("Gemm", ["a1", "w2", "b2"], ["z2"]),
            helper.make_node("Relu", ["z2"], ["a2"]),
            helper.make_node("Gemm", ["a2", "w3", "b3"], ["z3"]),
            helper.make_node("Sigmoid", ["z3"], ["score"]),
        ]
        graph = helper.make_graph(
            nodes,
            "hey_santro",
            [
                helper.make_tensor_value_info(
                    "input", TensorProto.FLOAT, ["batch", N_FRAMES, N_FEATURES]
                )
            ],
            [helper.make_tensor_value_info("score", TensorProto.FLOAT, ["batch", 1])],
            initializer=initializers,
        )
        model = helper.make_model(
            graph,
            producer_name="santro",
            opset_imports=[helper.make_opsetid("", 13)],
        )
        model.ir_version = 8  # readable by any onnxruntime ≥ 1.10
        onnx.checker.check_model(model)
        path.parent.mkdir(parents=True, exist_ok=True)
        onnx.save(model, str(path))
