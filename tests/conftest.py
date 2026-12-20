import pytest
from PIL import Image


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def conn(data_dir):
    from app import db
    c = db.connect()
    yield c
    c.close()


@pytest.fixture
def sample_image(tmp_path):
    def make(w=600, h=400, color=(200, 30, 30), name="sample.jpg"):
        p = tmp_path / name
        Image.new("RGB", (w, h), color).save(p)
        return p
    return make
