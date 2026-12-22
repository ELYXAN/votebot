"""Mac-Starter (packaging/mac/tally_mac.py): Datenordner, Zertifikate, Dialogtext."""
import importlib.util
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STARTER = os.path.join(ROOT, "packaging", "mac", "tally_mac.py")


def load(monkeypatch, home):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("TALLY_DATA_DIR", raising=False)
    spec = importlib.util.spec_from_file_location("tally_mac_test", STARTER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)          # main() läuft nur als Skript
    return mod


def test_data_dir_in_application_support(monkeypatch, tmp_path):
    mod = load(monkeypatch, tmp_path)
    assert mod.DATA_DIR == os.path.join(str(tmp_path), "Library", "Application Support", "Tally")
    monkeypatch.delenv("TALLY_DATA_DIR")


def test_certificates_and_dialog_text(monkeypatch, tmp_path):
    mod = load(monkeypatch, tmp_path)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    mod._use_bundled_certificates()
    import certifi
    assert os.environ["SSL_CERT_FILE"] == certifi.where()
    assert mod._applescript_text('a "b" \\c') == '"a \\"b\\" \\\\c"'
    monkeypatch.delenv("TALLY_DATA_DIR")


def test_app_launcher_script_is_valid_bash():
    sh = os.path.join(ROOT, "packaging", "mac", "Tally.sh")
    assert subprocess.run(["bash", "-n", sh]).returncode == 0
    assert os.access(sh, os.X_OK)
    assert sys.executable
