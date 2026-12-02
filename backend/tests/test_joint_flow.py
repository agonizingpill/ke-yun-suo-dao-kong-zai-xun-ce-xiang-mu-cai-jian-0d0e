"""Exercise the joint-sign flow against an in-memory SQLite database."""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from datetime import date, timedelta

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from lab import database
from lab.auth import hash_password
from lab.catalog_models import Measure, Series
from lab.constants import JointState, PanelState, TrialState
from lab.identity_models import Operator
from lab.joint_models import JointLink
from lab.joint_schema import JointCandidateForm
from lab.joint_service import issue_joint, normalize_joint, process_pending_joint, submit_joint
from lab.panel_models import Panel
from lab.panel_schema import CandidateForm
from lab.panel_service import issue_panel, process_pending, submit_candidate
from lab.run_models import CheckMark, WatchRun
from lab.trial_models import ShadowTrial

MEASURES = [(f"K-1{i}", f"锁定{i}", "码", "训练", True) for i in range(3)]
MEASURES += [(f"O-2{i}", f"可选{i}", "值", "媒体", False) for i in range(6)]


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    database.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()

    def no_redis(*_args, **_kwargs):
        raise RedisError("offline")

    monkeypatch.setattr("lab.panel_service.Redis.from_url", no_redis)
    monkeypatch.setattr("lab.joint_service.Redis.from_url", no_redis)

    for username, role in (("duan", "technician"), ("ning", "supervisor")):
        session.add(Operator(username=username, display_name=username, role=role,
                             password_digest=hash_password("x")))
    measures = []
    for code, label, unit, source, locked in MEASURES:
        row = Measure(code=code, label=label, unit=unit, source=source, locked=locked)
        session.add(row)
        measures.append(row)
    series = [Series(code="Y7", label="云脊七号"), Series(code="X3", label="霞岭三号")]
    session.add_all(series)
    session.commit()
    return {"db": session, "measures": measures, "series": series}


def add_runs(db, series, signal_column, seed_shift=0):
    """Historical runs where only one optional column separates the two labels."""
    history = date(2026, 11, 18)
    for day in range(1, 19):
        for shift_index, shift in enumerate(("dawn", "dusk")):
            label = (day + shift_index) % 2
            values = []
            for index, measure in enumerate(db["measures"]):
                if measure.locked:
                    values.append(1.0)
                elif index - 3 == signal_column:
                    values.append(10.0 + 50.0 * label + ((day + shift_index + seed_shift) % 3))
                else:
                    values.append(float((day * 7 + shift_index * 3 + index * 5) % 17))
            db["db"].add(WatchRun(series_id=series.id, ref=f"{series.code}-{day:02d}-{shift_index}",
                                  day=date(2026, 11, day), shift=shift, camera_review=bool(label),
                                  recorder="duan",
                                  marks=[CheckMark(measure_id=measure.id, value=value)
                                         for measure, value in zip(db["measures"], values, strict=True)]))
    for offset, shift in enumerate(("dawn", "dusk"), 1):
        values = [1.0 if measure.locked else float((offset * 3 + index) % 17)
                  for index, measure in enumerate(db["measures"])]
        db["db"].add(WatchRun(series_id=series.id, ref=f"{series.code}-TRIAL-{offset}",
                              day=history + timedelta(days=offset), shift=shift,
                              camera_review=False, recorder="duan",
                              marks=[CheckMark(measure_id=measure.id, value=value)
                                     for measure, value in zip(db["measures"], values, strict=True)]))
    db["db"].commit()


def approve_pair(db, panel):
    runs = list(db["db"].scalars(select(WatchRun).where(
        WatchRun.series_id == panel.series_id,
        WatchRun.day > panel.cutoff_day).order_by(WatchRun.day)))
    for run in runs:
        db["db"].add(ShadowTrial(panel_id=panel.id, run_id=run.id, shift=run.shift,
                                 notes="联签复核", state=TrialState.APPROVED,
                                 filed_by="duan", reviewed_by="ning", review_note="通过"))
    db["db"].commit()


def joint_form(db, title="联签试行", budget=2):
    return JointCandidateForm(series_a_id=db["series"][0].id, series_b_id=db["series"][1].id,
                              title=title, cutoff_day=date(2026, 11, 18), budget=budget)


def test_shared_fit_accepts_and_rejects(db):
    add_runs(db, db["series"][0], signal_column=0, seed_shift=1)
    add_runs(db, db["series"][1], signal_column=2, seed_shift=2)
    joint = submit_joint(db["db"], joint_form(db), "duan")
    assert joint.state == JointState.QUEUED
    assert {leg.base_panel_id for leg in joint.legs} == {None}
    assert process_pending_joint(db["db"]) is True
    db["db"].refresh(joint)
    assert joint.state == JointState.TRIAL
    assert all(leg.panel_id for leg in joint.legs)
    assert joint.metrics["eligible"] is True
    assert joint.metrics["worst_delta"] <= 0.15
    body = normalize_joint(db["db"], joint)
    assert len(body["legs"]) == 2
    assert body["legs"][0]["series_code"] == "Y7"
    assert body["legs"][1]["series_code"] == "X3"
    assert body["items"]

    # A budget of one cannot cover two different informative signals.
    rejected = submit_joint(db["db"], joint_form(db, title="预算过窄", budget=1), "duan")
    process_pending_joint(db["db"])
    db["db"].refresh(rejected)
    assert rejected.state == JointState.REJECTED
    assert rejected.metrics["eligible"] is False
    assert "0.15" in rejected.explanation


def test_issue_requires_both_shifts_and_switches_together(db):
    add_runs(db, db["series"][0], signal_column=0)
    add_runs(db, db["series"][1], signal_column=0)
    joint = submit_joint(db["db"], joint_form(db, title="一起切换"), "duan")
    process_pending_joint(db["db"])
    db["db"].refresh(joint)

    with pytest.raises(HTTPException):
        issue_joint(db["db"], joint.id, "ning", True)

    panels = [db["db"].get(Panel, leg.panel_id) for leg in joint.legs]
    approve_pair(db, panels[0])
    with pytest.raises(HTTPException):
        issue_joint(db["db"], joint.id, "ning", True)

    approve_pair(db, panels[1])
    issued = issue_joint(db["db"], joint.id, "ning", True)
    assert issued.state == JointState.ISSUED
    for series in db["series"]:
        db["db"].refresh(series)
    assert db["series"][0].current_panel_id == panels[0].id
    assert db["series"][1].current_panel_id == panels[1].id
    assert db["db"].scalar(select(JointLink)) is not None


def test_single_sign_after_filing_voids_joint(db):
    add_runs(db, db["series"][0], signal_column=0)
    add_runs(db, db["series"][1], signal_column=0)
    joint = submit_joint(db["db"], joint_form(db, title="先后测试"), "duan")
    process_pending_joint(db["db"])
    db["db"].refresh(joint)
    panels = [db["db"].get(Panel, leg.panel_id) for leg in joint.legs]
    for panel in panels:
        approve_pair(db, panel)

    single = submit_candidate(db["db"], CandidateForm(
        series_id=db["series"][0].id, title="单签候选", cutoff_day=date(2026, 11, 18), budget=2),
        "duan")
    process_pending(db["db"])
    db["db"].refresh(single)
    assert single.state == PanelState.TRIAL
    approve_pair(db, single)
    issue_panel(db["db"], single.id, "ning", True)

    with pytest.raises(HTTPException):
        issue_joint(db["db"], joint.id, "ning", True)
    db["db"].refresh(joint)
    assert joint.state == JointState.RETURNED
    db["db"].refresh(db["series"][1])
    assert db["series"][1].current_panel_id is None
    db["db"].refresh(panels[1])
    assert panels[1].state == PanelState.TRIAL


def test_single_sign_after_joint_must_keep_items_aligned(db):
    add_runs(db, db["series"][0], signal_column=0)
    add_runs(db, db["series"][1], signal_column=0)
    joint = submit_joint(db["db"], joint_form(db, title="联签生效"), "duan")
    process_pending_joint(db["db"])
    db["db"].refresh(joint)
    panels = [db["db"].get(Panel, leg.panel_id) for leg in joint.legs]
    for panel in panels:
        approve_pair(db, panel)
    issue_joint(db["db"], joint.id, "ning", True)

    differing = submit_candidate(db["db"], CandidateForm(
        series_id=db["series"][0].id, title="项目不同", cutoff_day=date(2026, 11, 18), budget=1),
        "duan")
    process_pending(db["db"])
    db["db"].refresh(differing)
    approve_pair(db, differing)
    assert {item.measure_id for item in differing.items if item.selected} != \
           {item.measure_id for item in panels[0].items if item.selected}
    with pytest.raises(HTTPException):
        issue_panel(db["db"], differing.id, "ning", True)

    same = submit_candidate(db["db"], CandidateForm(
        series_id=db["series"][0].id, title="项目相同", cutoff_day=date(2026, 11, 18), budget=2),
        "duan")
    process_pending(db["db"])
    db["db"].refresh(same)
    for item in same.items:
        item.selected = next(row.selected for row in panels[0].items
                             if row.measure_id == item.measure_id)
    db["db"].commit()
    approve_pair(db, same)
    issue_panel(db["db"], same.id, "ning", True)
    db["db"].refresh(db["series"][0])
    assert db["series"][0].current_panel_id == same.id


def test_joint_body_panel_cannot_be_signed_alone(db):
    add_runs(db, db["series"][0], signal_column=0)
    add_runs(db, db["series"][1], signal_column=0)
    joint = submit_joint(db["db"], joint_form(db, title="禁止拆签"), "duan")
    process_pending_joint(db["db"])
    db["db"].refresh(joint)
    panel = db["db"].get(Panel, joint.legs[0].panel_id)
    approve_pair(db, panel)
    with pytest.raises(HTTPException):
        issue_panel(db["db"], panel.id, "ning", True)
