"""The optional demo recorder can write to a fresh checkout's missing docs directory."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def recorder():
    path = Path(__file__).resolve().parents[1] / "scripts" / "record_demo.py"
    spec = importlib.util.spec_from_file_location("record_demo", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_save_gif_creates_missing_parent_and_preserves_frames(recorder, tmp_path, monkeypatch):
    output = tmp_path / "missing" / "docs" / "demo.gif"
    images = [Mock(), Mock()]
    opened = []

    def open_frame(path):
        image = images[len(opened)]
        opened.append(path)
        image.convert.return_value = image
        return image

    def save(path, **kwargs):
        assert Path(path).parent.is_dir()
        Path(path).write_bytes(b"GIF89a")

    images[0].save.side_effect = save
    image_api = SimpleNamespace(open=open_frame, ADAPTIVE=7)
    monkeypatch.setitem(sys.modules, "PIL", SimpleNamespace(Image=image_api))

    recorder.save_gif([("first.png", 2.2), ("second.png", 3.0)], str(output))
    assert output.read_bytes() == b"GIF89a"
    assert opened == ["first.png", "second.png"]
    images[0].save.assert_called_once_with(str(output), save_all=True, append_images=[images[1]],
                                          duration=[2200, 3000], loop=0, optimize=True)


def test_save_gif_works_with_existing_directory(recorder, tmp_path, monkeypatch):
    image = Mock()
    image.convert.return_value = image
    monkeypatch.setitem(sys.modules, "PIL", SimpleNamespace(Image=SimpleNamespace(open=Mock(return_value=image), ADAPTIVE=7)))
    output = tmp_path / "demo.gif"
    recorder.save_gif([("frame.png", 1.0)], str(output))
    image.save.assert_called_once()


def test_save_gif_surfaces_directory_errors(recorder, tmp_path, monkeypatch):
    image = Mock()
    image.convert.return_value = image
    monkeypatch.setitem(sys.modules, "PIL", SimpleNamespace(Image=SimpleNamespace(open=Mock(return_value=image), ADAPTIVE=7)))
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    with pytest.raises(OSError):
        recorder.save_gif([("frame.png", 1.0)], str(blocker / "demo.gif"))
    image.save.assert_not_called()
