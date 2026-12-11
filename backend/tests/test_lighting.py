import cv2
import numpy as np
from PIL import Image
import pytest

from app.image_processing.core import _LINEAR_F32
from app.image_processing.lighting import recolor_with_lighting
from app.image_processing.raster import ImageProcessingError


def _rgb(linear):
    encoded = np.where(linear <= 0.0031308, 12.92 * linear, 1.055 * linear ** (1 / 2.4) - 0.055)
    return np.uint8(np.clip(np.rint(encoded * 255), 0, 255))


def _wall(seed=2):
    rng = np.random.default_rng(seed)
    y, x = np.indices((315, 420), dtype=np.float32)
    grain = rng.standard_normal(x.shape).astype(np.float32)
    grain = 0.026 * grain + 0.085 * cv2.GaussianBlur(grain, (0, 0), 1.0)
    mortar = ((y % 32) < 3) | (((x + 31 * (y // 32 % 2)) % 62) < 3)
    pigment = (0.31 + grain - 0.09 * mortar)[..., None] * np.array([1.10, 0.99, 0.85], dtype=np.float32)
    edge = np.clip((x - 0.42 * y - 65) / 3., -60., 60.)
    shade = ((1. - 0.74 / (1. + np.exp(edge))) * (0.87 + 0.10 * y / y.max()))[..., None]
    return pigment, shade


def _glint(x, y, *, amount=0.18):
    yy, xx = np.indices((315, 420), dtype=np.float32)
    return (amount * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 10. ** 2)))[..., None]


def _tilt(linear):
    corners = np.float32([[0, 0], [419, 0], [419, 314], [0, 314]])
    transform = cv2.getPerspectiveTransform(corners, corners + np.float32([[18, 9], [-12, 18], [0, -12], [11, -7]]))
    return Image.fromarray(_rgb(cv2.warpPerspective(linear, transform, (420, 315), borderMode=cv2.BORDER_REFLECT)))


_TARGET = (0.40, 0.57, 0.44)


def test_views_only_render_supported_glints_and_keep_shadow_texture():
    pigment, shade = _wall()
    diffuse = pigment * shade
    main = Image.fromarray(_rgb(diffuse + _glint(273, 171)))
    reference = _tilt((diffuse + _glint(328, 220)) * 1.12)
    mask = Image.new("L", main.size)
    mask.paste(255, (8, 10, 405, 304))
    results = [recolor_with_lighting(main, mask, _TARGET, finish=finish, references=(reference,))
               for finish in ("matte", "satin", "gloss")]
    assert all(result.accepted == (0,) and result.status == "reflections_detected" for result in results)
    matte, satin, gloss = [np.asarray(result.image) for result in results]
    highlights = [frame[167:176, 269:278, 1].astype(np.int16) for frame in (matte, satin, gloss)]
    assert np.median(highlights[1] - highlights[0]) > 4
    assert np.median(highlights[2] - highlights[1]) > 4
    np.testing.assert_array_equal(gloss[212:229, 322:335], matte[212:229, 322:335])
    np.testing.assert_array_equal(gloss[100:240, 25:120], matte[100:240, 25:120])
    np.testing.assert_array_equal(gloss[np.asarray(mask) == 0], np.asarray(main)[np.asarray(mask) == 0])
    assert 4. < matte[100:160, 300:360, 1].std() < 26.


def test_views_do_not_force_gloss_without_reflection_evidence():
    pigment, shade = _wall()
    diffuse = pigment * shade
    main = Image.fromarray(_rgb(diffuse))
    mask = Image.new("L", main.size, 255)
    reference = _tilt(diffuse)
    matte, gloss = [recolor_with_lighting(main, mask, (0.95, 0.93, 0.88), finish=finish, references=(reference,))
                    for finish in ("matte", "gloss")]
    assert matte.accepted == gloss.accepted == (0,)
    assert matte.status == gloss.status == "no_reflection_evidence"
    assert gloss.image.tobytes() == matte.image.tobytes()
    assert np.quantile(np.asarray(gloss.image).mean(axis=2), 0.95) < 239


@pytest.mark.parametrize("kind", ["duplicate", "unrelated", "lighting", "repeated"])
def test_views_reject_unusable_matches(kind):
    pigment, shade = _wall()
    source = pigment * shade
    if kind == "repeated":
        tile = np.zeros((21, 28, 3), dtype=np.float32) + 0.25
        cv2.circle(tile, (9, 10), 4, (0.5, 0.5, 0.5), -1)
        source = np.tile(tile, (15, 15, 1))
    main = Image.fromarray(_rgb(source))
    if kind == "duplicate":
        reference = main.copy()
    elif kind == "unrelated":
        other, _ = _wall(13)
        reference = _tilt(other[::-1])
    elif kind == "lighting":
        reference = _tilt((pigment * shade[:, ::-1]) * np.array([0.85, 1., 1.45]))
    else:
        reference = _tilt(source)
    with pytest.raises(ImageProcessingError, match="No reference") as error:
        recolor_with_lighting(main, Image.new("L", main.size, 255), _TARGET, finish="gloss", references=(reference,))
    assert error.value.code == "lighting_alignment_failed"


def test_views_exclude_clipping_and_ignore_failed_secondary_reference():
    pigment, shade = _wall()
    diffuse = pigment * shade
    main = Image.fromarray(_rgb(diffuse + _glint(273, 171)))
    main.paste((255, 255, 255), (300, 90, 353, 135))
    reference = _tilt(diffuse)
    bad = Image.new("RGB", main.size, "white")
    mask = Image.new("L", main.size, 255)
    results = [recolor_with_lighting(main, mask, _TARGET, finish=finish, references=(bad, reference))
               for finish in ("matte", "gloss")]
    assert all(result.accepted == (1,) and result.status == "reflections_detected" for result in results)
    assert results[0].image.getpixel((320, 110)) == results[1].image.getpixel((320, 110))


def test_views_can_align_using_details_near_mask_edges():
    pigment, shade = _wall()
    source = pigment * shade
    source[45:270, 55:365] = 0.25
    main = Image.fromarray(_rgb(source))
    mask = Image.new("L", main.size)
    mask.paste(255, (49, 39, 371, 276))
    result = recolor_with_lighting(main, mask, _TARGET, finish="gloss", references=(_tilt(source),))
    assert result.accepted == (0,)
    assert result.status == "no_reflection_evidence"


def test_views_retry_matching_faint_wall_texture(monkeypatch):
    pigment, shade = _wall()
    source = 0.25 + 0.18 * (pigment * shade - 0.25)
    main = Image.fromarray(_rgb(source))
    mask = Image.new("L", main.size, 255)
    sift = cv2.SIFT_create
    thresholds = []

    def detector(**params):
        thresholds.append(params["contrastThreshold"])
        return sift(**params)

    monkeypatch.setattr(cv2, "SIFT_create", detector)
    result = recolor_with_lighting(main, mask, _TARGET, finish="gloss", references=(_tilt(source),))
    assert result.accepted == (0,)
    assert result.status == "no_reflection_evidence"
    assert thresholds == [0.04, 0.008]


def test_intrinsic_mode_renders_broad_glint_even_if_reference_is_rejected():
    pigment, shade = _wall()
    yy, xx = np.indices(pigment.shape[:2], dtype=np.float32)
    residual = 0.22 * np.exp(-((xx - 273) ** 2 + (yy - 171) ** 2) / (2 * 19. ** 2))
    residual = np.broadcast_to(residual[..., None], pigment.shape).copy()
    main = Image.fromarray(_rgb(pigment * shade + residual))
    mask = Image.new("L", main.size, 255)

    class Model:
        def predict(self, image):
            return pigment, np.broadcast_to(shade, pigment.shape).copy(), residual

    matte, gloss = [recolor_with_lighting(main, mask, _TARGET, finish=finish, model=Model(),
                                         references=(main.copy(),)) for finish in ("matte", "gloss")]
    assert matte.accepted == gloss.accepted == ()
    assert matte.status == gloss.status == "reflections_detected"
    assert gloss.image.getpixel((273, 171))[1] >= matte.image.getpixel((273, 171))[1] + 4


def test_intrinsic_mode_corrects_old_pigment_and_preserves_cast_shadow():
    pigment, shade = _wall()
    pigment[125:245, 275:385] *= 0.58
    albedo, shading = pigment, np.broadcast_to(shade, pigment.shape).copy()
    main = Image.fromarray(_rgb(albedo * shading))

    class Model:
        def predict(self, image):
            assert image is main
            return albedo, shading, np.zeros_like(albedo)

    result = recolor_with_lighting(main, Image.new("L", main.size, 255), _TARGET, finish="satin", model=Model())
    assert result.status == "no_reflection_evidence"
    source = _LINEAR_F32[np.asarray(main)][..., 1]
    painted = _LINEAR_F32[np.asarray(result.image)][..., 1]
    before = np.median(source[157:190, 290:340]) / np.median(source[157:190, 215:265])
    after = np.median(painted[157:190, 290:340]) / np.median(painted[157:190, 215:265])
    assert after > before + 0.25
    assert np.median(painted[175:220, 40:95]) < np.median(painted[175:220, 240:270]) * 0.4

    class WrongModel:
        def predict(self, image):
            return np.ones_like(albedo), np.ones_like(albedo), np.ones_like(albedo)

    with pytest.raises(ImageProcessingError) as failed:
        recolor_with_lighting(main, Image.new("L", main.size, 255), _TARGET, finish="satin", model=WrongModel())
    assert failed.value.code == "lighting_reconstruction_failed"
