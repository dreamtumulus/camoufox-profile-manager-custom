"""API models for the connection to the RPA platform."""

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
