"""
CampusPulse（校园脉冲）Pydantic 请求与响应模型
"""
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ScheduleItem(BaseModel):
    id: str = Field("", max_length=40)
    title: str = Field(..., min_length=1, max_length=120)
    date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    location: str = Field("", max_length=100)


class ProfileUpdateRequest(BaseModel):
    student_name: str = Field("林同学", min_length=1, max_length=60)
    grade: str = Field("2024级", min_length=2, max_length=20)
    year_label: str = Field("大三", min_length=1, max_length=20)
    education: str = Field("本科生", min_length=1, max_length=20)
    major_category: str = Field("工科", min_length=1, max_length=30)
    gpa: float = Field(3.45, ge=0.0, le=5.0)
    failed_courses: int = Field(0, ge=0, le=50)
    second_class_credits: float = Field(2.5, ge=0.0, le=20.0)
    second_class_required: float = Field(4.0, ge=0.0, le=20.0)
    schedule: List[ScheduleItem] = Field(default_factory=list)


class IngestRequest(BaseModel):
    raw_text: str = Field("", description="群聊消息、长文通知或截图识别文本")
    image_base64: Optional[str] = Field(None, description="可选：通知截图 Base64 DataURL")
    source_channel: str = Field("校园通知群", max_length=80)
    seed_notice_id: Optional[str] = Field(None, description="可选：一键载入预置示例通知 ID")


class TaskPatchRequest(BaseModel):
    is_done: Optional[bool] = None
    is_archived: Optional[bool] = None


class DraftRequest(BaseModel):
    event_id: str = Field(..., min_length=1, max_length=64)
    draft_type: str = Field("auto", description="auto / counselor_sign / defer_apply / inquiry")


class RuleAskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)


class RuleUploadRequest(BaseModel):
    category: str = Field("本校自定义规章", max_length=60)
    source_ref: str = Field("", max_length=160)
    title: str = Field("本校规章手册", max_length=120)
    content: str = Field(..., min_length=10, max_length=50000)
    filename: Optional[str] = Field(None, max_length=120)
