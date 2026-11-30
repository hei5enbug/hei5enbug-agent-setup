import os

import pytest

HEALTHY_MACHINE = "1,8,0.5,0.5"


@pytest.fixture(autouse=True)
def healthy_machine(monkeypatch):
    """한 컴퓨터의 실제 부하와 남은 공간이 프롬프트 맥락 줄을 바꾸지 않도록 모든 시험에서 건강한 값을 주입한다."""
    monkeypatch.setenv("HEI5ENBUG_MACHINE_COUNTERS_FOR_TESTS", HEALTHY_MACHINE)


@pytest.fixture(autouse=True)
def no_session_status_files(monkeypatch):
    """역할 실행기와 캠페인이 시험 중에 실제 상태 폴더에 작업 상태 파일을 남기지 않도록 세션 ID를 지운다."""
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture(autouse=True)
def no_inherited_session_role(monkeypatch):
    """작업자나 하위 세션 안에서 시험을 돌려도 물려받은 역할과 부모 세션 표시가 훅의 동작을 바꾸지 않도록 지운다."""
    monkeypatch.delenv("HEI5ENBUG_ASSIGNED_ROLE", raising=False)
    monkeypatch.delenv("HEI5ENBUG_PARENT_SESSION", raising=False)


@pytest.fixture
def fake_eval_hosts(tmp_path, monkeypatch):
    """실행 계획을 검증하는 시험이 설치된 호스트 명령의 유무에 영향을 받지 않는다."""
    for name in ("claude", "codex"):
        executable = tmp_path / name
        executable.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
