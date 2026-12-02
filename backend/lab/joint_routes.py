from fastapi import APIRouter
from sqlalchemy import select

from .auth import Current, Db, Supervisor, Technician
from .joint_models import JointPanel
from .joint_schema import JointCandidateForm, JointIssueForm
from .joint_service import issue_joint, joint_by_id, normalize_joint, submit_joint

router = APIRouter(prefix="/joints", tags=["联签面板"])


def _many(db, rows):
    return [normalize_joint(db, row) for row in rows]


@router.get("")
def joints(db: Db, _operator: Current):
    rows = db.scalars(select(JointPanel).order_by(JointPanel.id.desc()).limit(60))
    return _many(db, rows)


@router.get("/{joint_id}")
def joint(joint_id: int, db: Db, _operator: Current):
    return normalize_joint(db, joint_by_id(db, joint_id))


@router.post("", status_code=202)
def candidate(form: JointCandidateForm, db: Db, operator: Technician):
    joint = submit_joint(db, form, operator.username)
    return normalize_joint(db, joint)


@router.post("/{joint_id}/issue")
def issue(joint_id: int, form: JointIssueForm, db: Db, operator: Supervisor):
    return normalize_joint(db, issue_joint(db, joint_id, operator.username, form.confirm_shadow))
