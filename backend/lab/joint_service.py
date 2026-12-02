import logging
from uuid import uuid4

from fastapi import HTTPException
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .audit import record
from .catalog import require_series
from .catalog_models import Measure, Series
from .constants import JointState, PanelState, Shift, TrialState
from .joint_models import JointItem, JointLeg, JointLink, JointPanel
from .panel_models import Panel, PanelItem
from .panel_service import panel_by_id
from .rfe_ranker import InadequateSample, fit_shared
from .run_models import WatchRun
from .settings import QUEUE_KEY, REDIS_URL
from .trial_models import ShadowTrial

JOINT_NO_MATCH = "在共同预算下找不到两种车型分差均不超过 0.15 的自选项搭配，联签退回。"
LEG_SWAPPED = "申报后现用版已被单签更换，联签退回，两边均不切换。"


def joint_by_id(db, joint_id, *, lock=False):
    query = select(JointPanel).where(JointPanel.id == joint_id)
    joint = db.scalar(query.with_for_update() if lock else query)
    if joint is None:
        raise HTTPException(404, "找不到联签候选。")
    return joint


def _series_rows(db):
    return {item.id: item for item in db.scalars(select(Series))}


def selected_ids(panel):
    return {item.measure_id for item in panel.items if item.selected}


def linked_partner(db, series_id):
    link = db.scalar(select(JointLink).where(
        (JointLink.series_a_id == series_id) | (JointLink.series_b_id == series_id),
    ))
    if link is None:
        return None
    return link.series_b_id if link.series_a_id == series_id else link.series_a_id


def return_joint_if_stale(db, series_id):
    """A single-sign swap voids any pending joint candidate touching that series.

    Called inside the single-sign transaction after the new version is set, so
    the joint cannot later switch a series whose active version changed.
    """
    return _return_joints_touching(db, {series_id}, keep_id=None)


def _return_joints_touching(db, series_ids, keep_id):
    stopped = []
    pending = select(JointPanel).where(
        JointPanel.state.in_((JointState.QUEUED, JointState.TRIAL))).with_for_update()
    for joint in db.scalars(pending):
        if joint.id == keep_id:
            continue
        if not series_ids & {leg.series_id for leg in joint.legs}:
            continue
        joint.state = JointState.RETURNED
        joint.explanation = LEG_SWAPPED
        record(db, "system", "return_joint_panel", joint.reference)
        stopped.append(joint.reference)
    return stopped


def normalize_joint(db, row):
    series = _series_rows(db)
    legs = []
    for leg in sorted(row.legs, key=lambda item: item.series_id):
        base = db.get(Panel, leg.base_panel_id) if leg.base_panel_id else None
        panel = db.get(Panel, leg.panel_id) if leg.panel_id else None
        current = series[leg.series_id].current_panel_id if leg.series_id in series else None
        legs.append({
            "series_id": leg.series_id,
            "series_code": series[leg.series_id].code if leg.series_id in series else "",
            "base_panel_id": leg.base_panel_id,
            "base_reference": base.reference if base else None,
            "panel_id": leg.panel_id,
            "panel_reference": panel.reference if panel else None,
            "current_panel_id": current,
            "base_stale": row.state != JointState.ISSUED and leg.base_panel_id != current,
            "switched": row.state == JointState.ISSUED and leg.panel_id == current,
        })
    return {"id": row.id, "reference": row.reference, "title": row.title,
            "cutoff_day": row.cutoff_day.isoformat(), "budget": row.budget, "state": row.state,
            "requested_by": row.requested_by, "issued_by": row.issued_by,
            "explanation": row.explanation, "metrics": row.metrics, "legs": legs,
            "items": [{"id": item.measure_id, "selected": item.selected} for item in row.items]}


def submit_joint(db, form, actor):
    if form.series_a_id == form.series_b_id:
        raise HTTPException(409, "联签需选择两种不同车型。")
    first, second = sorted((form.series_a_id, form.series_b_id))
    require_series(db, first, lock=True)
    require_series(db, second, lock=True)
    available = len(list(db.scalars(select(Measure.id).where(Measure.locked.is_(False)))))
    if form.budget >= available:
        raise HTTPException(409, f"共同预算须少于现有 {available} 项，不含任何锁定项目。")
    joint = JointPanel(reference="RJ-" + uuid4().hex[:10].upper(), title=form.title,
                       cutoff_day=form.cutoff_day, budget=form.budget,
                       state=JointState.QUEUED, requested_by=actor)
    for series_id in (form.series_a_id, form.series_b_id):
        series = require_series(db, series_id)
        joint.legs.append(JointLeg(series_id=series_id, base_panel_id=series.current_panel_id))
    db.add(joint)
    record(db, actor, "request_joint_panel", joint.reference)
    db.commit()
    _notify(joint.id)
    return joint


def _notify(joint_id):
    try:
        Redis.from_url(REDIS_URL, socket_timeout=3, socket_connect_timeout=2).lpush(
            QUEUE_KEY, f"joint:{joint_id}")
    except RedisError:
        logging.getLogger("ropeway.panels").warning(
            "Redis delayed; DB joint candidate available: %s", joint_id)


def _series_metrics(leg, series_scores, joint_reference):
    score = series_scores[leg.series_id]
    folds = [{"held_days": compact["held_days"], "compact": compact["score"],
              "full": full["score"]}
             for compact, full in zip(score["folds"], score["full_folds"], strict=True)]
    return {"model": "shared subset + LinearSVC", "seed": 1080, "samples": score["samples"],
            "compact_score": score["compact_score"], "full_score": score["full_score"],
            "delta": score["delta"], "folds": folds,
            "series_id": leg.series_id, "joint_reference": joint_reference}


def process_pending_joint(db):
    joint = db.scalar(select(JointPanel).where(JointPanel.state == JointState.QUEUED)
                      .order_by(JointPanel.id).limit(1).with_for_update(skip_locked=True))
    if joint is None:
        return False
    series_rows = {leg.series_id: require_series(db, leg.series_id) for leg in joint.legs}
    if any(leg.base_panel_id != series_rows[leg.series_id].current_panel_id for leg in joint.legs):
        joint.state = JointState.RETURNED
        joint.explanation = LEG_SWAPPED
        record(db, "system", "return_joint_panel", joint.reference)
        db.commit()
        return True
    measures = list(db.scalars(select(Measure).order_by(Measure.id)))
    series_runs, series_code = {}, {}
    for leg in joint.legs:
        series = series_rows[leg.series_id]
        series_code[leg.series_id] = series.code
        series_runs[leg.series_id] = list(db.scalars(select(WatchRun).where(
            WatchRun.series_id == leg.series_id, WatchRun.day <= joint.cutoff_day,
        ).order_by(WatchRun.day, WatchRun.id)))
    try:
        chosen, metrics = fit_shared(series_runs, measures, joint.budget)
    except InadequateSample as exc:
        joint.state, joint.explanation = JointState.REJECTED, str(exc)
    else:
        joint.metrics = metrics
        if chosen is None:
            joint.state, joint.explanation = JointState.REJECTED, JOINT_NO_MATCH
        else:
            for item in measures:
                joint.items.append(JointItem(measure_id=item.id,
                                             selected=item.locked or item.id in chosen))
            for leg in joint.legs:
                body = Panel(
                    series_id=leg.series_id, title=f"{joint.title} · {series_code[leg.series_id]}",
                    reference="RP-" + uuid4().hex[:10].upper(), cutoff_day=joint.cutoff_day,
                    budget=joint.budget, state=PanelState.TRIAL, requested_by=joint.requested_by,
                    explanation="联签共同自选项，等待早、晚两班分别复核。",
                    metrics=_series_metrics(leg, metrics["series"], joint.reference),
                    items=[PanelItem(measure_id=item.measure_id, selected=item.selected)
                           for item in joint.items],
                )
                db.add(body)
                db.flush()
                leg.panel_id = body.id
            joint.state = JointState.TRIAL
            joint.explanation = "两种车型采用同一套自选项，分别完成双班复核后一起切换。"
    record(db, "worker", "rank_joint_" + joint.state, joint.reference)
    db.commit()
    return True


def _require_trial_pair(db, panel):
    if panel is None or panel.state != PanelState.TRIAL:
        raise HTTPException(409, "联签的两边面板都须处于影子试行阶段。")
    entries = list(db.scalars(select(ShadowTrial).where(
        ShadowTrial.panel_id == panel.id, ShadowTrial.state == TrialState.APPROVED,
    )))
    if {row.shift for row in entries} != {Shift.DAWN, Shift.DUSK}:
        raise HTTPException(409, "联签每一侧都须早班和晚班回执复核通过。")
    locked = set(db.scalars(select(Measure.id).where(Measure.locked.is_(True))))
    if locked.difference(selected_ids(panel)):
        raise HTTPException(409, "联签面板遗漏锁定项目，禁止签发。")


def issue_joint(db, joint_id, actor, confirmed):
    joint = joint_by_id(db, joint_id)
    # Lock every series row in id order; single signing does the same, so the two
    # paths serialise and the later one is judged against the committed state.
    series = {row.id: row for row in db.scalars(
        select(Series).order_by(Series.id).with_for_update())}
    series_ids = sorted(leg.series_id for leg in joint.legs)
    if any(series_id not in series for series_id in series_ids):
        raise HTTPException(404, "找不到车型台账。")
    db.refresh(joint, with_for_update=True)
    if joint.state != JointState.TRIAL:
        raise HTTPException(409, "只有完成拟合的联签候选可切换。")
    if not confirmed or actor == joint.requested_by:
        raise HTTPException(409, "班长需确认独立签发和影子用途。")
    legs = sorted(joint.legs, key=lambda leg: leg.series_id)
    if any(leg.panel_id is None for leg in legs):
        raise HTTPException(409, "联签候选尚未生成两侧面板。")
    panels = [panel_by_id(db, leg.panel_id, lock=True) for leg in legs]
    if any(leg.base_panel_id != series[leg.series_id].current_panel_id for leg in legs):
        joint.state = JointState.RETURNED
        joint.explanation = LEG_SWAPPED
        record(db, actor, "return_joint_panel", joint.reference)
        db.commit()
        raise HTTPException(409, joint.explanation)
    for panel in panels:
        _require_trial_pair(db, panel)
    for leg, panel in zip(legs, panels, strict=True):
        if series[leg.series_id].current_panel_id is not None:
            previous = panel_by_id(db, series[leg.series_id].current_panel_id, lock=True)
            previous.state = PanelState.ARCHIVED
        panel.state, panel.issued_by = PanelState.ISSUED, actor
        series[leg.series_id].current_panel_id = panel.id
    joint.state, joint.issued_by = JointState.ISSUED, actor
    pair = tuple(series_ids)
    link = db.scalar(select(JointLink).where(JointLink.series_a_id == pair[0],
                                             JointLink.series_b_id == pair[1]))
    if link is None:
        db.add(JointLink(series_a_id=pair[0], series_b_id=pair[1], joint_id=joint.id))
    else:
        link.joint_id = joint.id
    # Any other pending joint on these series can no longer switch both sides
    # from its filed base versions.
    _return_joints_touching(db, set(series_ids), keep_id=joint.id)
    record(db, actor, "issue_joint_panel", joint.reference)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(409, "联签切换失败，两边均保持原版本。") from None
    return joint
