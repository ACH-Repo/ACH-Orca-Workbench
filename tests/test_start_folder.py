"""Started where nothing can be kept, e.g. from the Windows Start menu (System32)."""

import os
import sys

import pytest

from orca_workbench.core import project, start_folder


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    return tmp_path


@pytest.fixture
def no_writing(monkeypatch):
    real = os.open

    def refuse(path, flags, *a, **k):
        if flags & os.O_CREAT:
            raise PermissionError(13, "Permission denied", path)
        return real(path, flags, *a, **k)
    monkeypatch.setattr(os, "open", refuse)


def test_an_ordinary_folder_stays(home):
    assert start_folder.settle() == ""
    assert os.path.basename(os.getcwd()) == "here" and os.listdir(".") == []


def test_where_writing_is_not_allowed(home, no_writing):
    assert start_folder.settle() == str(home / "Orcastrator")
    assert os.path.samefile(os.getcwd(), str(home / "Orcastrator"))


def test_the_folder_of_the_program(home, monkeypatch):
    monkeypatch.setattr(sys, "argv", [os.path.join(os.getcwd(), "orca-workbench-gui.exe")])
    assert start_folder.settle() == str(home / "Orcastrator")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_the_folder_of_windows_itself():
    assert not start_folder.suits(os.path.join(os.environ["SystemRoot"], "System32"))


def test_saving_where_it_is_not_allowed_says_so(home, no_writing):
    """With tempfile.mkstemp this never came back on Windows."""
    with pytest.raises(PermissionError):
        project.save_project(project.Project(), str(home / "here" / "a.orcast"))
