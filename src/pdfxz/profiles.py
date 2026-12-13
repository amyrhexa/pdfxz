"""Explicit compression profiles.

Ghostscript's coarse ``-dPDFSETTINGS`` presets (``/screen``, ``/ebook`` ...)
have drifted between Ghostscript versions, so pdfxz does not use them. Each
user-facing level maps to an explicit set of image-downsampling switches.

Only image *resolution* and the downsample threshold differ between profiles.
Image filters and JPEG quality are left at Ghostscript's own defaults, so
exact output sizes can still vary a little between Ghostscript versions.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CompressionProfile:
    """A named, documented set of Ghostscript image-handling settings."""

    key: str
    label: str
    description: str
    color_image_resolution: int
    gray_image_resolution: int
    mono_image_resolution: int
    downsample_threshold: float = 1.5
    color_downsample_type: str = "/Bicubic"
    gray_downsample_type: str = "/Bicubic"
    mono_downsample_type: str = "/Bicubic"

    def gs_args(self) -> list[str]:
        """Ghostscript arguments implementing this profile.

        Excludes ``-sOutputFile`` and the input path; the compressor adds them.
        """
        return [
            "-sDEVICE=pdfwrite",
            "-dCompatibilityLevel=1.6",
            "-dNOPAUSE",
            "-dQUIET",
            "-dBATCH",
            "-dCompressFonts=true",
            "-dSubsetFonts=true",
            "-dEmbedAllFonts=true",
            "-dDetectDuplicateImages=true",
            "-dDoThumbnails=false",
            "-dCreateJobTicket=false",
            "-dPreserveEPSInfo=false",
            "-dPreserveOPIComments=false",
            "-dPreserveOverprintSettings=false",
            "-dUCRandBGInfo=/Remove",
            "-dDownsampleColorImages=true",
            f"-dColorImageDownsampleType={self.color_downsample_type}",
            f"-dColorImageResolution={self.color_image_resolution}",
            f"-dColorImageDownsampleThreshold={self.downsample_threshold}",
            "-dDownsampleGrayImages=true",
            f"-dGrayImageDownsampleType={self.gray_downsample_type}",
            f"-dGrayImageResolution={self.gray_image_resolution}",
            f"-dGrayImageDownsampleThreshold={self.downsample_threshold}",
            "-dDownsampleMonoImages=true",
            f"-dMonoImageDownsampleType={self.mono_downsample_type}",
            f"-dMonoImageResolution={self.mono_image_resolution}",
            f"-dMonoImageDownsampleThreshold={self.downsample_threshold}",
        ]


QUALITY_PROFILES: dict[str, CompressionProfile] = {
    "maximum": CompressionProfile(
        key="maximum",
        label="Maximum Quality",
        description="Barely touches your images. Best for archives and printing.",
        color_image_resolution=300,
        gray_image_resolution=300,
        mono_image_resolution=1200,
        downsample_threshold=2.0,
    ),
    "high": CompressionProfile(
        key="high",
        label="High Quality",
        description="Looks great on screen and in print, with a modest size cut.",
        color_image_resolution=200,
        gray_image_resolution=200,
        mono_image_resolution=600,
        downsample_threshold=1.5,
    ),
    "balanced": CompressionProfile(
        key="balanced",
        label="Balanced",
        description="The everyday choice: good for email and sharing.",
        color_image_resolution=150,
        gray_image_resolution=150,
        mono_image_resolution=300,
        downsample_threshold=1.5,
    ),
    "strong": CompressionProfile(
        key="strong",
        label="Strong Compression",
        description="Noticeably smaller files; images are a bit softer.",
        color_image_resolution=120,
        gray_image_resolution=120,
        mono_image_resolution=200,
        downsample_threshold=1.3,
    ),
    "maximum-compression": CompressionProfile(
        key="maximum-compression",
        label="Maximum Compression",
        description="Smallest possible size. Images will look visibly rougher.",
        color_image_resolution=72,
        gray_image_resolution=72,
        mono_image_resolution=150,
        downsample_threshold=1.0,
    ),
}

# Explicit order (lightest -> strongest) so UI widgets never depend on dict order.
QUALITY_ORDER: tuple[str, ...] = (
    "maximum",
    "high",
    "balanced",
    "strong",
    "maximum-compression",
)

DEFAULT_QUALITY = "balanced"


def get_profile(key: str) -> CompressionProfile:
    """Look up a profile by key, raising a clear error for unknown keys."""
    try:
        return QUALITY_PROFILES[key]
    except KeyError as exc:
        valid = ", ".join(sorted(QUALITY_PROFILES))
        raise KeyError(
            f"Unknown quality profile '{key}'. Valid options: {valid}"
        ) from exc
