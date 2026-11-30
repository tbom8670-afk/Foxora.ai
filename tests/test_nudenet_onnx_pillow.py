"""No-network tests of the cv2-free adapter to NudeNet 3.4.2's model."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

from modules import experimental_visual_scanner as scanner
from modules import nudenet_onnx_pillow as adapter


class Session:
    def __init__(self):
        self.input = None

    def run(self, outputs, inputs):
        self.input = inputs['input']
        # 22 features: box center/width/height + 18 class confidence scores.
        data = np.zeros((1, 22, 3), dtype=np.float32)
        data[0, :4, 0] = [80, 80, 64, 64]
        data[0, 4 + 3, 0] = .91  # FEMALE_BREAST_EXPOSED
        data[0, :4, 1] = [81, 80, 64, 64]
        data[0, 4 + 3, 1] = .87  # overlap; suppressed by NMS
        data[0, :4, 2] = [250, 80, 50, 50]
        data[0, 4 + 1, 2] = .9  # FACE_FEMALE, distinct box
        return [data]


def test_decoder_and_numpy_pillow_preprocessing_no_cv2(tmp_path):
    image = tmp_path / 'example.png'
    Image.new('RGB', (320, 160), (255, 0, 0)).save(image)
    detector = adapter.NudeDetector.__new__(adapter.NudeDetector)
    detector.session = Session()
    detector.input_name = 'input'
    result = detector.detect(str(image))
    assert detector.session.input.shape == (1, 3, 320, 320)
    assert detector.session.input.dtype == np.float32
    assert detector.session.input[0, 0, 40, 40] == 1.0  # red channel
    assert detector.session.input[0, :, 300, 40].sum() == 0  # bottom padding
    assert len(result) == 2
    assert result[0]['class'] == 'FEMALE_BREAST_EXPOSED'
    assert abs(result[0]['score'] - .91) < .001
    assert result[1]['class'] == 'FACE_FEMALE'


def test_model_path_does_not_import_upstream_cv2_wrapper(tmp_path):
    package = tmp_path / 'nudenet'
    package.mkdir()
    (package / '320n.onnx').write_bytes(b'0' * 1_000_001)
    spec = SimpleNamespace(submodule_search_locations=[str(package)])
    with patch.object(adapter.importlib.util, 'find_spec', return_value=spec):
        assert adapter.model_path() == package / '320n.onnx'


def test_scanner_dependencies_do_not_require_cv2():
    def find(name):
        assert name != 'cv2'
        return SimpleNamespace(submodule_search_locations=['/tmp'])
    with (patch.object(scanner.importlib.util, 'find_spec', side_effect=find),
          patch.object(scanner.shutil, 'which', return_value='/usr/bin/tool'),
          patch.object(scanner.subprocess, 'run', return_value=SimpleNamespace(
              stdout='List of available languages: eng fas'))):
        assert scanner._requirements() == []
