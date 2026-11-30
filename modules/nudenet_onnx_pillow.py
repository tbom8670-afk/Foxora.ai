"""NudeNet 3.4.2's bundled 320n model without OpenCV/Qt on Android.

The label order, square right/bottom padding, RGB CHW / 255 input and
class-agnostic IoU NMS follow NudeNet 3.4.2. Uses only numpy, Pillow and
Android-native python-onnxruntime. This is a pilot: output scores are model
confidence, NOT a percentage of skin or a verified moderation decision.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

_LABELS = (
    "FEMALE_GENITALIA_COVERED", "FACE_FEMALE", "BUTTOCKS_EXPOSED",
    "FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED",
    "MALE_BREAST_EXPOSED", "ANUS_EXPOSED", "FEET_EXPOSED",
    "BELLY_COVERED", "FEET_COVERED", "ARMPITS_COVERED",
    "ARMPITS_EXPOSED", "FACE_MALE", "BELLY_EXPOSED",
    "MALE_GENITALIA_EXPOSED", "ANUS_COVERED",
    "FEMALE_BREAST_COVERED", "BUTTOCKS_COVERED",
)


def model_path():
    # find_spec checks the installed package location without importing
    # nudenet/__init__.py, which imports cv2 on Termux and would fail.
    spec = importlib.util.find_spec("nudenet")
    folders = getattr(spec, "submodule_search_locations", None)
    if not folders:
        raise FileNotFoundError("NudeNet model package not installed")
    model = Path(next(iter(folders))) / "320n.onnx"
    if not model.is_file() or model.stat().st_size < 1_000_000:
        raise FileNotFoundError("NudeNet 320n.onnx model missing or incomplete")
    return model


class NudeDetector:
    """Minimal detect(path) interface matching NudeNet; no cv2 import."""

    def __init__(self, model=None):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1  # leave phone CPU for the bot
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(model or model_path()), sess_options=options,
            providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def detect(self, image_path):
        import numpy as np
        from PIL import Image

        with Image.open(image_path) as image:
            # Media is capped earlier, but check decoded pixels here too.
            if image.width * image.height > 12_000_000:
                raise ValueError("image too large")
            image = image.convert("RGB")
            width, height = image.size
            square = max(width, height)
            canvas = Image.new("RGB", (square, square), (0, 0, 0))
            canvas.paste(image, (0, 0))
            resized = canvas.resize((320, 320), Image.Resampling.BILINEAR)
            blob = (np.asarray(resized, dtype=np.float32)
                    .transpose(2, 0, 1)[None, ...] / 255.0)

        output = self.session.run(None, {self.input_name: blob})[0]
        rows = np.squeeze(output)
        if rows.ndim != 2:
            raise ValueError("unexpected NudeNet output rank")
        if rows.shape[0] == 4 + len(_LABELS):
            rows = rows.T
        if rows.shape[1] != 4 + len(_LABELS):
            raise ValueError("unexpected NudeNet output shape")
        labels = rows[:, 4:].argmax(axis=1)
        scores = rows[np.arange(len(rows)), labels + 4]
        candidates = np.flatnonzero(scores >= 0.25)
        # Limit NMS work even for an anomalous model output.
        candidates = candidates[np.argsort(scores[candidates])[::-1]][:300]
        if len(candidates) == 0:
            return []
        coords = rows[candidates, :4]
        xy1 = (coords[:, :2] - coords[:, 2:] / 2) * (square / 320.0)
        xy2 = (coords[:, :2] + coords[:, 2:] / 2) * (square / 320.0)
        xy1[:, 0] = np.clip(xy1[:, 0], 0, width)
        xy1[:, 1] = np.clip(xy1[:, 1], 0, height)
        xy2[:, 0] = np.clip(xy2[:, 0], 0, width)
        xy2[:, 1] = np.clip(xy2[:, 1], 0, height)
        area = np.maximum(0, xy2[:, 0] - xy1[:, 0]) * np.maximum(
            0, xy2[:, 1] - xy1[:, 1])
        remaining = np.flatnonzero(area > 0)
        detections = []
        while len(remaining):
            index = int(remaining[0])
            source = int(candidates[index])
            x, y = xy1[index]
            detections.append({
                "class": _LABELS[int(labels[source])],
                "score": float(scores[source]),
                "box": [int(x), int(y),
                        int(xy2[index, 0] - x), int(xy2[index, 1] - y)],
            })
            rest = remaining[1:]
            if not len(rest):
                break
            intersect1 = np.maximum(xy1[index], xy1[rest])
            intersect2 = np.minimum(xy2[index], xy2[rest])
            sizes = np.maximum(intersect2 - intersect1, 0)
            overlap = sizes[:, 0] * sizes[:, 1]
            union = area[index] + area[rest] - overlap
            iou = overlap / np.maximum(union, 1e-9)
            remaining = rest[iou <= 0.45]
        return detections
