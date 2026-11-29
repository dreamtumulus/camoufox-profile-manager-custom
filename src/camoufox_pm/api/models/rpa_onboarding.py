"""API models for the connection to the RPA platform and for its systems."""

from typing import Literal

from pydantic import BaseModel, Field


class ConnectionData(BaseModel):
    """The saved address and key as they may be shown. The key itself never leaves the server."""

    saved: bool = Field(
        ..., description="Whether an address and a key are saved on this installation"
    )
    url: str = Field(
        ..., description="The platform's address; the usual one while nothing is saved"
    )
    preview: str | None = Field(
        default=None,
        description="The key's first twelve characters and last four; less of a short key",
    )
    key_name: str | None = Field(
        default=None, description="What the platform calls this key, when it says"
    )
    read_at: str | None = Field(default=None, description="When the platform last accepted the key")
    refused: bool = Field(default=False, description="The platform refused the key when last asked")
    refused_at: str | None = None
    encrypted: bool | None = Field(
        default=None,
        description="False when the key is kept unencrypted for want of CPM_SECRET_KEY",
    )


class ConnectionRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=500)
    key: str = Field(..., min_length=1, max_length=2000)


class ConnectionSavedData(BaseModel):
    connection: ConnectionData
    replaced: bool = Field(..., description="Another address or key was saved before")


class SystemParam(BaseModel):
    """A parameter a system asks for, as a field a form can show."""

    key: str
    label: str = Field(..., description="The platform's own title for it, or the key")
    type: Literal["text", "number", "select"]
    required: bool
    options: list[str] | None = Field(default=None, description="For a select")
    hint: str | None = Field(default=None, description="The platform's own description of it")


class SystemData(BaseModel):
    """A system of the RPA platform that accounts can be onboarded to."""

    code: str
    name: str = Field(..., description="As the platform's system management calls it")
    version: str = Field(..., description="The version that has the two onboarding flows")
    open: bool = Field(
        ...,
        description="Whether the platform has it open. Opening and closing is done on the platform",
    )
    params: list[SystemParam]
    params_supported: bool = Field(
        ...,
        description="False when the system asks for a parameter this app cannot show yet",
    )
    picked: bool = Field(..., description="Ticked on this installation, to be onboarded to")
    values: dict[str, str] = Field(..., description="What is filled in for it on this installation")


class SystemsData(BaseModel):
    connection: ConnectionData
    systems: list[SystemData]
    problem: str | None = Field(
        default=None,
        description=(
            "Why the systems could not be read: `rpa_key_refused`, `rpa_unavailable` or "
            "`rpa_response_invalid`. The list is then empty"
        ),
    )


class PickedRequest(BaseModel):
    picked: bool


class PickedData(BaseModel):
    code: str
    picked: bool


class ParamsRequest(BaseModel):
    values: dict[str, str] = Field(..., max_length=50)


class ParamsData(BaseModel):
    code: str
    values: dict[str, str]
