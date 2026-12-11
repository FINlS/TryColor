from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator, model_validator

Theme = Literal["system", "light", "dark"]
Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]
RefreshToken = Annotated[SecretStr, Field(min_length=43, max_length=43)]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[EmailStr, Field(max_length=254)]
    password: Password

    @field_validator("password")
    @classmethod
    def valid_utf8(cls, value: SecretStr) -> SecretStr:
        try:
            value.get_secret_value().encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Invalid password encoding") from None
        return value


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: RefreshToken


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class AccountSettings(BaseModel):
    theme: Theme
    onboarding_complete: bool


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    theme: Theme | None = None
    onboarding_complete: bool | None = None

    @model_validator(mode="after")
    def populated_fields(self):
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("At least one non-null setting is required")
        return self
