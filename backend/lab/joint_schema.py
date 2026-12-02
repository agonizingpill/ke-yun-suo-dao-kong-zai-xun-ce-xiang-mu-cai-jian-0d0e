from datetime import date

from pydantic import BaseModel, Field, model_validator


class JointCandidateForm(BaseModel):
    series_a_id: int = Field(gt=0)
    series_b_id: int = Field(gt=0)
    title: str = Field(min_length=4, max_length=64)
    cutoff_day: date
    budget: int = Field(ge=1, le=12)

    @model_validator(mode="after")
    def distinct_series(self):
        if self.series_a_id == self.series_b_id:
            raise ValueError("联签需选择两种不同车型。")
        return self


class JointIssueForm(BaseModel):
    confirm_shadow: bool
