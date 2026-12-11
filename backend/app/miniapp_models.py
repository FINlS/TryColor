from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.image_processing.core import PaintFinish

Coordinate = Annotated[int, Field(strict=True, ge=0, le=2047)]
Length = Annotated[int, Field(strict=True, ge=1, le=2048)]
Version = Annotated[int, Field(strict=True, ge=1, lt=2**31 - 1)]
HexColor = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ProjectName(Payload):
    name: Annotated[str, Field(min_length=1, max_length=120)]


class RevisionEdit(Payload):
    rotation: Literal[0, 90, 180, 270] = 0
    crop: tuple[Coordinate, Coordinate, Length, Length] | None = None


class Hint(Payload):
    x: Coordinate
    y: Coordinate
    label: Annotated[int, Field(strict=True, ge=0, le=1)]


class Selection(Payload):
    mode: Literal["edges", "smart"]
    points: Annotated[list[Hint], Field(min_length=1, max_length=8)]
    fill_small_holes: StrictBool = False

    @model_validator(mode="after")
    def check_points(self) -> Self:
        if not any(point.label for point in self.points):
            raise ValueError("Expected a foreground point")
        if self.mode == "edges" and (len(self.points) != 1 or self.fill_small_holes):
            raise ValueError("Edge selection accepts one point")
        return self


class MaskRestore(Payload):
    expected_version: Version
    version: Version


class WhiteBalance(Payload):
    red: Annotated[int, Field(strict=True, ge=50, le=200)]
    blue: Annotated[int, Field(strict=True, ge=50, le=200)]


class SurfaceVersion(Payload):
    surface_id: UUID
    version: Version


class Estimate(Payload):
    surface_id: UUID | None = None
    version: Version | None = None
    point: tuple[Coordinate, Coordinate] | None = None

    @model_validator(mode="after")
    def check_sample(self) -> Self:
        if self.point is not None and self.surface_id is None and self.version is None:
            return self
        if self.point is None and self.surface_id is not None and self.version is not None:
            return self
        raise ValueError("Expected a point or a versioned surface")


class Paint(SurfaceVersion):
    hex: HexColor
    finish: PaintFinish = "matte"
    lighting: Literal["standard", "views", "iid", "simulation"] = "standard"
    reference_ids: Annotated[tuple[UUID, ...], Field(max_length=2)] = ()
    light_point: tuple[Annotated[int, Field(strict=True, ge=0, le=1000)],
                       Annotated[int, Field(strict=True, ge=0, le=1000)]] | None = None
    glare: tuple[Annotated[int, Field(strict=True, ge=0, le=1000)],
                 Annotated[int, Field(strict=True, ge=0, le=1000)],
                 Annotated[int, Field(strict=True, ge=25, le=200)],
                 Annotated[int, Field(strict=True, ge=0, le=200)]] | None = None

    @model_validator(mode="after")
    def check_references(self) -> Self:
        if len(set(self.reference_ids)) != len(self.reference_ids):
            raise ValueError("Expected distinct reference photos")
        if (self.lighting == "standard" and self.reference_ids) or (self.lighting == "views" and not self.reference_ids):
            raise ValueError("Reference photos do not match the lighting mode")
        if self.lighting == "simulation":
            if len(self.reference_ids) != int(self.light_point is not None) or (self.glare is None and self.light_point is None):
                raise ValueError("Simulation requires a glare or a marked light photo")
        elif self.light_point is not None or self.glare is not None:
            raise ValueError("Light settings are only used for simulation")
        return self


class PaintSave(Paint):
    preview_id: UUID | None = None

    @model_validator(mode="after")
    def check_preview(self) -> Self:
        if (self.lighting == "standard") != (self.preview_id is None):
            raise ValueError("A preview ID is required only for enhanced lighting")
        return self


class Color(Payload):
    hex: HexColor


class Compare(Payload):
    first: HexColor
    second: HexColor


class CatalogPhoto(SurfaceVersion):
    revision_id: UUID


class CatalogQuery(Payload):
    mode: Literal["official", "demo"]
    hex: HexColor | None = None
    photo: CatalogPhoto | None = None

    @model_validator(mode="after")
    def check_query(self) -> Self:
        if (self.hex is None) == (self.photo is None):
            raise ValueError("Expected a color or a photo estimate")
        return self
