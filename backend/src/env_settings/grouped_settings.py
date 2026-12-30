"""Cohesive Pydantic settings groups composed into AppSettings (config boundaries)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, Field, field_validator, model_validator
from typing_extensions import Self

from src.env_settings.parsing import (
    parse_heuristic_resize_max_side,
    parse_hybrid_max_frames,
    parse_max_frames_to_send,
    parse_photos_max_single_bytes,
    parse_time_limit_sec,
)
from src.env_settings.pipeline_analysis_execution_strings import (
    validate_pipeline_analysis_strategy_for_settings,
)
from src.env_settings.sqlserver_resolution import default_sqlserver_connection_string

ArtifactStorageProvider = Literal["local", "s3", "gcs"]

# Claude many-image requests reject any side > 2000px. Prefer CLAUDE_MULTI_IMAGE_MAX_DIMENSION;
# when only legacy ANTHROPIC_VISION_MAX_IMAGE_SIDE is set (often 2048), clamp to 1800.
_CLAUDE_MULTI_IMAGE_SAFE_DEFAULT = 1800


def _resolve_claude_multi_image_max_dimension() -> int:
    claude = (os.getenv("CLAUDE_MULTI_IMAGE_MAX_DIMENSION") or "").strip()
    if claude:
        return int(claude)
    legacy = (os.getenv("ANTHROPIC_VISION_MAX_IMAGE_SIDE") or "").strip()
    if legacy:
        return min(int(legacy), _CLAUDE_MULTI_IMAGE_SAFE_DEFAULT)
    return _CLAUDE_MULTI_IMAGE_SAFE_DEFAULT


class LlmProviderSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # API Configuration
    gemini_api_key: str = Field(
        default_factory=lambda: os.getenv("GEMINI_API_KEY", ""),
        description="API key de Gemini. Requerida para usar el servicio.",
    )
    gemini_model_name: str = Field(
        default_factory=lambda: os.getenv("GEMINI_MODEL_NAME", "gemini-2.0-flash-exp"),
        description="Nombre del modelo de Gemini a usar.",
    )
    gemini_max_retries: int = Field(
        default_factory=lambda: int(os.getenv("GEMINI_MAX_RETRIES", "3")),
        ge=1,
        le=10,
        description="Número máximo de reintentos en llamadas a Gemini (1 a 10).",
    )
    gemini_retry_delay: float = Field(
        default_factory=lambda: float(os.getenv("GEMINI_RETRY_DELAY", "1.0")),
        ge=0.1,
        le=60.0,
        description="Espera inicial entre reintentos en segundos (0.1 a 60).",
    )
    # Stage 2.2.D / default LLM provider for pipeline runs without per-job override
    llm_provider: str = Field(
        default_factory=lambda: (os.getenv("LLM_PROVIDER", "gemini") or "gemini").strip().lower(),
        description=(
            "Default pipeline provider: gemini, openai, claude, or deepseek (legacy; deepseek is remapped "
            "to gemini for new runs). Env: LLM_PROVIDER."
        ),
    )
    llm_pricing_catalog_json: str = Field(
        default_factory=lambda: (os.getenv("LLM_PRICING_CATALOG_JSON", "") or "").strip(),
        description=(
            "JSON catalog for provider/model pricing snapshots used to compute call cost. "
            'Shape: {"version": "...", "currency": "USD", "entries": [{"provider": "openai", '
            '"model": "gpt-4o", "input_cost_per_million": 5, "output_cost_per_million": 15, ...}]}. '
            "Env: LLM_PRICING_CATALOG_JSON."
        ),
    )
    llm_pricing_catalog_version: str = Field(
        default_factory=lambda: (os.getenv("LLM_PRICING_CATALOG_VERSION", "") or "").strip(),
        description=(
            "Optional pricing catalog version label persisted into llm_cost_snapshot.pricing_snapshot. "
            "Env: LLM_PRICING_CATALOG_VERSION."
        ),
    )
    openai_api_key: str = Field(
        default_factory=lambda: os.getenv("OPENAI_API_KEY", ""),
        description="OpenAI API key (used when llm_provider=openai). Env: OPENAI_API_KEY.",
    )
    openai_model: str = Field(
        default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4o"),
        description="OpenAI model name (used when llm_provider=openai). Env: OPENAI_MODEL.",
    )
    openai_request_timeout_sec: float = Field(
        default_factory=lambda: float(os.getenv("OPENAI_REQUEST_TIMEOUT_SEC", "120")),
        ge=5.0,
        le=600.0,
        description="HTTP timeout (seconds) for OpenAI API calls. Env: OPENAI_REQUEST_TIMEOUT_SEC.",
    )
    openai_vision_max_image_side: int = Field(
        default_factory=lambda: int(os.getenv("OPENAI_VISION_MAX_IMAGE_SIDE", "2048")),
        ge=512,
        le=4096,
        description="Max longest side (px) for images sent to OpenAI vision (downscaled if larger). Env: OPENAI_VISION_MAX_IMAGE_SIDE.",
    )
    anthropic_api_key: str = Field(
        default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""),
        description="Anthropic API key for Claude (pipeline provider claude). Env: ANTHROPIC_API_KEY.",
    )
    anthropic_model: str = Field(
        default_factory=lambda: (
            os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-20250514") or "claude-sonnet-4-20250514"
        ).strip(),
        description="Default Claude model id when job omits model_name. Env: ANTHROPIC_MODEL.",
    )
    anthropic_request_timeout_sec: float = Field(
        default_factory=lambda: float(os.getenv("ANTHROPIC_REQUEST_TIMEOUT_SEC", "120")),
        ge=5.0,
        le=600.0,
        description="HTTP timeout (seconds) for Anthropic API calls. Env: ANTHROPIC_REQUEST_TIMEOUT_SEC.",
    )
    anthropic_vision_max_image_side: int = Field(
        default_factory=lambda: _resolve_claude_multi_image_max_dimension(),
        ge=512,
        le=4096,
        description=(
            "Max longest side (px) for images sent to Claude vision (multi-image safe default 1800). "
            "Env: CLAUDE_MULTI_IMAGE_MAX_DIMENSION (preferred). Legacy ANTHROPIC_VISION_MAX_IMAGE_SIDE "
            "is clamped to 1800 when CLAUDE_MULTI_IMAGE_MAX_DIMENSION is unset (Claude many-image "
            "hard limit is 2000px)."
        ),
    )
    anthropic_image_jpeg_quality: int = Field(
        default_factory=lambda: int(os.getenv("CLAUDE_IMAGE_JPEG_QUALITY", "88")),
        ge=1,
        le=100,
        description="JPEG quality for Claude multimodal image encoding. Env: CLAUDE_IMAGE_JPEG_QUALITY.",
    )
    openai_image_jpeg_quality: int = Field(
        default_factory=lambda: int(os.getenv("OPENAI_IMAGE_JPEG_QUALITY", "88")),
        ge=1,
        le=100,
        description="JPEG quality for OpenAI multimodal image encoding. Env: OPENAI_IMAGE_JPEG_QUALITY.",
    )
    anthropic_max_output_tokens: int = Field(
        default_factory=lambda: int(os.getenv("ANTHROPIC_MAX_OUTPUT_TOKENS", "16384")),
        ge=1024,
        le=200000,
        description="Max output tokens for Claude Messages API. Env: ANTHROPIC_MAX_OUTPUT_TOKENS.",
    )
    anthropic_max_retries: int = Field(
        default_factory=lambda: int(os.getenv("ANTHROPIC_MAX_RETRIES", "4")),
        ge=1,
        le=10,
        description=(
            "Max attempts for Claude Messages API calls (includes first try). Retries apply only to "
            "PROVIDER_OVERLOADED (529) and RATE_LIMIT (429). Other classes (e.g. TIMEOUT) are still "
            "classified for observability but are not retried here. Env: ANTHROPIC_MAX_RETRIES."
        ),
    )
    anthropic_retry_base_delay_sec: float = Field(
        default_factory=lambda: float(os.getenv("ANTHROPIC_RETRY_BASE_DELAY_SEC", "1.0")),
        ge=0.1,
        le=60.0,
        description=(
            "Base delay (seconds) for exponential backoff between Claude retries; small jitter is added. "
            "Env: ANTHROPIC_RETRY_BASE_DELAY_SEC."
        ),
    )
    hybrid_prompt: str = Field(
        default_factory=lambda: (os.getenv("HYBRID_PROMPT", "global_v22") or "global_v22").strip(),
        description=(
            "Hybrid prompt profile key for **non–aisle-hybrid defaults and documentation** (e.g. global_v21, "
            "global_v21_b, global_v22). Aisle process jobs **always** compose ``global_v22`` for the protected "
            "hybrid body. Env: HYBRID_PROMPT. Distinct from `prompt_version` (traceability label only)."
        ),
    )
    prompt_version: str | None = Field(
        default_factory=lambda: (os.getenv("PROMPT_VERSION") or "").strip() or None,
        description=(
            "**traceability only**: optional logical label copied into "
            "`prompt_composition['prompt_version']` for audit and future comparison (e.g. v1, experiment-A). "
            "Does **not** select prompt content; does **not** override `hybrid_prompt` / profile resolution; "
            "does **not** affect prompt hashes. Per-job `RunContext.job_prompt_version` overrides this when set. "
            "Env: PROMPT_VERSION."
        ),
    )
    # Comma-separated lists for POST /process model pickers (corrections)
    processing_gemini_models: str = Field(
        default_factory=lambda: (
            os.getenv(
                "PROCESSING_GEMINI_MODELS",
                "gemini-2.0-flash-exp,gemini-1.5-flash,gemini-1.5-pro",
            )
            or "gemini-2.0-flash-exp"
        ),
        description="Comma-separated Gemini model ids offered in processing-provider-options. Env: PROCESSING_GEMINI_MODELS.",
    )
    processing_openai_models: str = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_OPENAI_MODELS", "gpt-4o,gpt-4o-mini,gpt-4-turbo") or "gpt-4o"
        ),
        description="Comma-separated OpenAI model ids for processing-provider-options / POST /process. Env: PROCESSING_OPENAI_MODELS.",
    )
    processing_claude_models: str = Field(
        default_factory=lambda: (
            os.getenv(
                "PROCESSING_CLAUDE_MODELS",
                "claude-sonnet-4-20250514,claude-3-5-sonnet-20241022",
            )
            or "claude-sonnet-4-20250514"
        ),
        description="Comma-separated Claude model ids for processing-provider-options. Env: PROCESSING_CLAUDE_MODELS.",
    )
    # DeepSeek (OpenAI-compatible Chat Completions API)
    deepseek_api_key: str = Field(
        default_factory=lambda: os.getenv("DEEPSEEK_API_KEY", ""),
        description="Deprecated: DeepSeek is no longer selectable for new executions. Env: DEEPSEEK_API_KEY.",
    )
    deepseek_model: str = Field(
        default_factory=lambda: (
            os.getenv("DEEPSEEK_MODEL", "deepseek-chat") or "deepseek-chat"
        ).strip(),
        description="Default DeepSeek model id when job omits model_name. Env: DEEPSEEK_MODEL.",
    )
    deepseek_api_base_url: str = Field(
        default_factory=lambda: (
            os.getenv("DEEPSEEK_API_BASE_URL", "https://api.deepseek.com")
            or "https://api.deepseek.com"
        ).strip(),
        description="OpenAI-compatible API base URL for DeepSeek. Env: DEEPSEEK_API_BASE_URL.",
    )
    deepseek_request_timeout_sec: float = Field(
        default_factory=lambda: float(os.getenv("DEEPSEEK_REQUEST_TIMEOUT_SEC", "120")),
        ge=5.0,
        le=600.0,
        description="HTTP timeout (seconds) for DeepSeek API calls. Env: DEEPSEEK_REQUEST_TIMEOUT_SEC.",
    )
    deepseek_vision_max_image_side: int = Field(
        default_factory=lambda: int(os.getenv("DEEPSEEK_VISION_MAX_IMAGE_SIDE", "2048")),
        ge=512,
        le=4096,
        description=(
            "Reserved max image side (px); multimodal image jobs are blocked for DeepSeek until the "
            "hosted API supports them. Env: DEEPSEEK_VISION_MAX_IMAGE_SIDE."
        ),
    )
    processing_deepseek_models: str = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_DEEPSEEK_MODELS", "deepseek-chat") or "deepseek-chat"
        ),
        description=(
            "Comma-separated DeepSeek model ids for processing-provider-options (text-only Chat API; "
            "image-based hybrid analysis is not supported). Env: PROCESSING_DEEPSEEK_MODELS."
        ),
    )
    pipeline_analysis_execution_strategy: str = Field(
        default_factory=lambda: (
            (os.getenv("PIPELINE_ANALYSIS_EXECUTION_STRATEGY", "single") or "single")
            .strip()
            .lower()
        ),
        description=(
            "hybrid analysis provider strategy: single (default); multi_parallel "
            "(all listed providers must succeed); multi_sequential or multi_fallback (alias) "
            "for sequential fallback (first success only, not full sequential comparison). "
            "This is **not** automatic per-job runtime failover — explicit job.provider_name is "
            "never silently replaced by another vendor. Env: PIPELINE_ANALYSIS_EXECUTION_STRATEGY."
        ),
    )
    pipeline_analysis_extra_provider_keys: str = Field(
        default_factory=lambda: (
            os.getenv("PIPELINE_ANALYSIS_EXTRA_PROVIDER_KEYS", "") or ""
        ).strip(),
        description=(
            "comma-separated extra logical pipeline providers after the job/settings primary "
            "(e.g. openai,claude). Used when strategy is multi_parallel or multi_sequential. "
            "Env: PIPELINE_ANALYSIS_EXTRA_PROVIDER_KEYS."
        ),
    )

    @field_validator("gemini_api_key")
    @classmethod
    def validate_api_key(cls, v: str) -> str:
        if not v:
            pass
        return v

    @field_validator("llm_provider")
    @classmethod
    def validate_llm_provider(cls, v: str) -> str:
        v = (v or "gemini").strip().lower()
        if v not in ("gemini", "openai", "claude", "deepseek"):
            raise ValueError("llm_provider must be one of: gemini, openai, claude, deepseek")
        return v

    @field_validator("pipeline_analysis_execution_strategy")
    @classmethod
    def validate_pipeline_analysis_execution_strategy(cls, v: str) -> str:
        return validate_pipeline_analysis_strategy_for_settings(v)


class PipelineVisionSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # Frame Extraction Settings
    extract_fps: float = Field(
        default_factory=lambda: float(os.getenv("EXTRACT_FPS", "1.0")),
        ge=0.1,
        le=60.0,
        description="Frames por segundo a extraer del video (0.1 a 60).",
    )
    max_frames_to_send: int | None = Field(
        default_factory=parse_max_frames_to_send,
        description="Máximo de frames a enviar a Gemini (None = sin límite). Env: MAX_FRAMES_TO_SEND ('' o '0' = sin límite).",
    )
    frame_stride: int = Field(
        default_factory=lambda: int(os.getenv("FRAME_STRIDE", "1")),
        ge=1,
        le=1000,
        description="Cada cuántos frames tomar tras la selección (1 = todos). Acelera videos largos sin truncar por error.",
    )
    time_limit_sec: float | None = Field(
        default_factory=parse_time_limit_sec,
        description="Procesar solo frames con timestamp_seconds <= este valor. Env: TIME_LIMIT_SEC. None = sin límite.",
    )
    hybrid_max_frames: int | None = Field(
        default_factory=parse_hybrid_max_frames,
        description="Máximo de frames representativos en modo hybrid (None = sin límite). Env: HYBRID_MAX_FRAMES ('' o '0' = sin límite, 1..10000).",
    )
    v3_allow_missing_supplier_prompt_fallback: bool = Field(
        default_factory=lambda: (
            os.getenv("V3_ALLOW_MISSING_SUPPLIER_PROMPT_FALLBACK", "").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Emergency only: when true, v3 process_aisle jobs continue with protected-base-only prompts "
            "if no active supplier_prompt_configs row matches scope (fallback_used=true in metadata). "
            "Default false: jobs fail before the pipeline with NO_ACTIVE_SUPPLIER_PROMPT_CONFIG. "
            "Env: V3_ALLOW_MISSING_SUPPLIER_PROMPT_FALLBACK."
        ),
    )

    # Image Preprocessing (Bloque 7)
    resize_max_side: int = Field(
        default_factory=lambda: int(os.getenv("RESIZE_MAX_SIDE", "1280")),
        ge=320,
        le=4096,
        description="Tamaño máximo del lado de la imagen al redimensionar (320 a 4096 píxeles).",
    )
    jpeg_quality: int = Field(
        default_factory=lambda: int(os.getenv("JPEG_QUALITY", "85")),
        ge=1,
        le=100,
        description="Calidad JPEG al guardar frames (1 a 100).",
    )
    similarity_sample_size: int = Field(
        default_factory=lambda: int(os.getenv("SIMILARITY_SAMPLE_SIZE", "100")),
        ge=16,
        le=512,
        description="Tamaño de muestra para comparación en filtro de similitud (16 a 512).",
    )

    # Sprint A: Detection, tracking, ROI, view selection
    detector_mode: str = Field(
        default_factory=lambda: os.getenv("DETECTOR_MODE", "stub").strip().lower(),
        description="Modo del detector: stub, heuristic, synthetic. Env: DETECTOR_MODE.",
    )
    use_synthetic_detection: bool = Field(
        default_factory=lambda: (
            os.getenv("USE_SYNTHETIC_DETECTION", "").strip().lower() in ("1", "true", "yes")
        ),
        description="Si True, el detector devuelve 2 bboxes fijos por frame (para probar pipeline sin modelo). Env: USE_SYNTHETIC_DETECTION.",
    )
    detection_conf_threshold: float = Field(
        default_factory=lambda: float(os.getenv("DETECTION_CONF_THRESHOLD", "0.5")),
        ge=0.0,
        le=1.0,
        description="Umbral de confianza para detección de pallets (0 a 1).",
    )
    # Heuristic detector (detector_mode=heuristic)
    heuristic_resize_max_side: int | None = Field(
        default_factory=lambda: parse_heuristic_resize_max_side(),
        description="Si > 0, redimensionar frame antes de detección heurística (lado mayor). 0 = no resize. Env: HEURISTIC_RESIZE_MAX_SIDE.",
    )
    heuristic_min_area_ratio: float = Field(
        default_factory=lambda: float(os.getenv("HEURISTIC_MIN_AREA_RATIO", "0.05")),
        ge=0.001,
        le=0.5,
        description="Área mínima del contorno como fracción del área del frame (heurística). Env: HEURISTIC_MIN_AREA_RATIO.",
    )
    heuristic_aspect_ratio_min: float = Field(
        default_factory=lambda: float(os.getenv("HEURISTIC_ASPECT_RATIO_MIN", "0.6")),
        ge=0.2,
        le=5.0,
        description="Aspect ratio mínimo (ancho/alto) para contornos. Env: HEURISTIC_ASPECT_RATIO_MIN.",
    )
    heuristic_aspect_ratio_max: float = Field(
        default_factory=lambda: float(os.getenv("HEURISTIC_ASPECT_RATIO_MAX", "2.5")),
        ge=0.2,
        le=5.0,
        description="Aspect ratio máximo (ancho/alto) para contornos. Env: HEURISTIC_ASPECT_RATIO_MAX.",
    )
    heuristic_max_detections_per_frame: int = Field(
        default_factory=lambda: int(os.getenv("HEURISTIC_MAX_DETECTIONS_PER_FRAME", "3")),
        ge=1,
        le=20,
        description="Máximo de bboxes por frame (heurística). Env: HEURISTIC_MAX_DETECTIONS_PER_FRAME.",
    )
    heuristic_iou_nms_threshold: float = Field(
        default_factory=lambda: float(os.getenv("HEURISTIC_IOU_NMS_THRESHOLD", "0.5")),
        ge=0.0,
        le=1.0,
        description="IoU umbral para NMS: suprimir detecciones con IoU mayor. Env: HEURISTIC_IOU_NMS_THRESHOLD.",
    )
    tracker_type: str = Field(
        default_factory=lambda: os.getenv("TRACKER_TYPE", "bytetrack"),
        description="Tipo de tracker: bytetrack o sort.",
    )
    tracker_min_hits: int = Field(
        default_factory=lambda: int(os.getenv("TRACKER_MIN_HITS", "3")),
        ge=1,
        le=20,
        description="Mínimo de hits para confirmar track.",
    )
    tracker_max_age: int = Field(
        default_factory=lambda: int(os.getenv("TRACKER_MAX_AGE", "30")),
        ge=1,
        le=100,
        description="Máximo de frames sin detección para mantener track.",
    )
    roi_padding_pct: float = Field(
        default_factory=lambda: float(os.getenv("ROI_PADDING_PCT", "0.12")),
        ge=0.0,
        le=0.5,
        description="Padding del ROI como fracción del lado mayor del bbox (0 a 0.5).",
    )
    roi_max_side: int = Field(
        default_factory=lambda: int(os.getenv("ROI_MAX_SIDE", "1280")),
        ge=320,
        le=2048,
        description="Lado máximo del ROI al redimensionar (320 a 2048).",
    )
    roi_jpeg_quality: int = Field(
        default_factory=lambda: int(os.getenv("ROI_JPEG_QUALITY", "85")),
        ge=1,
        le=100,
        description="Calidad JPEG del ROI (1 a 100).",
    )
    min_views: int = Field(
        default_factory=lambda: int(os.getenv("MIN_VIEWS", "3")),
        ge=1,
        le=10,
        description="Mínimo de vistas por track para enviar a Gemini.",
    )
    target_views: int = Field(
        default_factory=lambda: int(os.getenv("TARGET_VIEWS", "4")),
        ge=1,
        le=10,
        description="Vistas objetivo por track.",
    )
    max_views: int = Field(
        default_factory=lambda: int(os.getenv("MAX_VIEWS", "5")),
        ge=1,
        le=10,
        description="Máximo de vistas por track.",
    )
    view_selection_blur_percentile: float = Field(
        default_factory=lambda: float(os.getenv("VIEW_SELECTION_BLUR_PERCENTILE", "0.25")),
        ge=0.0,
        le=1.0,
        description="Percentil de blur por debajo del cual se descartan observaciones (0 a 1).",
    )
    view_selection_min_frame_gap_diversity: int = Field(
        default_factory=lambda: int(os.getenv("VIEW_SELECTION_MIN_FRAME_GAP_DIVERSITY", "3")),
        ge=0,
        le=30,
        description="Mínimo salto en frame_idx para considerar vista distinta (diversidad). Env: VIEW_SELECTION_MIN_FRAME_GAP_DIVERSITY.",
    )
    view_selection_max_iou_suppress: float = Field(
        default_factory=lambda: float(os.getenv("VIEW_SELECTION_MAX_IOU_SUPPRESS", "0.8")),
        ge=0.0,
        le=1.0,
        description="Si dos vistas están muy cerca en tiempo y sus bboxes tienen IoU > este valor, se descarta una. 0 = desactivado. Env: VIEW_SELECTION_MAX_IOU_SUPPRESS.",
    )
    view_selection_enable_diversity: bool = Field(
        default_factory=lambda: (
            os.getenv("VIEW_SELECTION_ENABLE_DIVERSITY", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description="Usar selección en 2 fases (anchors + greedy diversidad) con phash/centroid dedup. Env: VIEW_SELECTION_ENABLE_DIVERSITY.",
    )
    view_selection_phash_near_dup_thr: int = Field(
        default_factory=lambda: int(os.getenv("VIEW_SELECTION_PHASH_NEAR_DUP_THR", "4")),
        ge=0,
        le=64,
        description="Distancia Hamming pHash: si min dist a seleccionados <= este valor, se descarta candidato. Env: VIEW_SELECTION_PHASH_NEAR_DUP_THR.",
    )
    view_selection_centroid_near_dup_thr: float = Field(
        default_factory=lambda: float(os.getenv("VIEW_SELECTION_CENTROID_NEAR_DUP_THR", "0.03")),
        ge=0.0,
        le=1.0,
        description="Distancia euclídea entre centroides normalizados: si <= este valor, se descarta candidato. Env: VIEW_SELECTION_CENTROID_NEAR_DUP_THR.",
    )
    view_selection_anchor_window_frames: int = Field(
        default_factory=lambda: int(os.getenv("VIEW_SELECTION_ANCHOR_WINDOW_FRAMES", "15")),
        ge=0,
        le=100,
        description="Ventana en frames (±N) para elegir anchor en cada segmento temporal. Env: VIEW_SELECTION_ANCHOR_WINDOW_FRAMES.",
    )
    view_selection_diversity_weight: float = Field(
        default_factory=lambda: float(os.getenv("VIEW_SELECTION_DIVERSITY_WEIGHT", "0.35")),
        ge=0.0,
        le=1.0,
        description="Peso del bonus de diversidad en fase greedy (0.35 = 35%%). Env: VIEW_SELECTION_DIVERSITY_WEIGHT.",
    )
    debug_view_selection: bool = Field(
        default_factory=lambda: (
            os.getenv("DEBUG_VIEW_SELECTION", "false").strip().lower() in ("1", "true", "yes")
        ),
        description="Incluir view_selection_debug en pipeline_debug y reasons en manifest. Env: DEBUG_VIEW_SELECTION.",
    )

    # Sprint 6B: Re-ID (optional, default off)
    reid_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("REID_ENABLED", "false").strip().lower() in ("1", "true", "yes")
        ),
        description="Activar Re-ID (pHash/CLIP + DSU merge) después de tracking, antes de view selection. Env: REID_ENABLED.",
    )
    reid_signature_k: int = Field(
        default_factory=lambda: int(os.getenv("REID_SIGNATURE_K", "2")),
        ge=1,
        le=5,
        description="Número de ROIs por track para firma Re-ID (1 a 5). Env: REID_SIGNATURE_K.",
    )
    reid_max_gap_frames: int = Field(
        default_factory=lambda: int(os.getenv("REID_MAX_GAP_FRAMES", "240")),
        ge=0,
        le=10000,
        description="Gap máximo en frames entre tracks para candidatos Re-ID (~8s a 30fps). Env: REID_MAX_GAP_FRAMES.",
    )
    reid_dx_max: float = Field(
        default_factory=lambda: float(os.getenv("REID_DX_MAX", "0.20")),
        ge=0.0,
        le=1.0,
        description="Diferencia máxima en x normalizada (0..1) entre end_centroid de un track y start_centroid del otro. Env: REID_DX_MAX.",
    )
    reid_dy_max: float = Field(
        default_factory=lambda: float(os.getenv("REID_DY_MAX", "0.25")),
        ge=0.0,
        le=1.0,
        description="Diferencia máxima en y normalizada (0..1) para gating espacial Re-ID. Env: REID_DY_MAX.",
    )
    phash_max_dist: int = Field(
        default_factory=lambda: int(os.getenv("PHASH_MAX_DIST", "10")),
        ge=0,
        le=64,
        description="Distancia Hamming máxima entre pHash de ROIs para considerar par como candidato Re-ID. Env: PHASH_MAX_DIST.",
    )
    clip_min_sim: float = Field(
        default_factory=lambda: float(os.getenv("CLIP_MIN_SIM", "0.92")),
        ge=0.0,
        le=1.0,
        description="Similitud coseno mínima CLIP para confirmar merge de tracks (0 a 1). Env: CLIP_MIN_SIM.",
    )

    @field_validator("max_frames_to_send")
    @classmethod
    def validate_max_frames_to_send(cls, v: int | None) -> int | None:
        if v is None or v == 0:
            return None
        if v < 1 or v > 10000:
            raise ValueError("max_frames_to_send debe ser None/0 (sin límite) o entre 1 y 10000")
        return v

    @field_validator("detector_mode")
    @classmethod
    def validate_detector_mode(cls, v: str) -> str:
        v = (v or "stub").strip().lower()
        if v not in ("stub", "heuristic", "synthetic"):
            return "stub"
        return v


class PathsOutputSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # Output Configuration
    output_dir: str = Field(
        default_factory=lambda: os.getenv("OUTPUT_DIR", "output"),
        description="Directorio donde se guardarán los resultados.",
    )

    @field_validator("output_dir")
    @classmethod
    def validate_output_dir(cls, v: str) -> str:
        """Strip, drop trailing slashes, expand ``~``; relative paths stay relative (no ``resolve()``)."""
        if not v or not isinstance(v, str):
            return "output"
        s = v.strip().rstrip("/\\")
        if not s:
            return "output"
        return str(Path(s).expanduser())


class ApiRuntimeSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # API Server (Stage 7)
    raspberry_device_token: str = Field(
        default_factory=lambda: (os.getenv("RASPBERRY_DEVICE_TOKEN", "") or "").strip(),
        description="Shared technical secret for the Raspberry recognition-config route.",
    )
    raspberry_device_online_grace_seconds: int = Field(
        default_factory=lambda: max(
            30,
            int((os.getenv("RASPBERRY_DEVICE_ONLINE_GRACE_SECONDS") or "120").strip() or "120"),
        ),
        ge=30,
        description=(
            "Seconds after last heartbeat a registered Raspberry device is shown as online "
            "in the web UI. Env: RASPBERRY_DEVICE_ONLINE_GRACE_SECONDS."
        ),
    )
    api_key: str = Field(
        default_factory=lambda: os.getenv("API_KEY", ""),
        description=(
            "Optional shared secret for internal path prefixes only (Model A). "
            "Public browser/mobile clients use JWT — do not embed API_KEY in VITE_* or mobile bundles. "
            "Env: API_KEY."
        ),
    )
    api_key_required_path_prefixes: str = Field(
        default_factory=lambda: (os.getenv("API_KEY_REQUIRED_PATH_PREFIXES", "") or "").strip(),
        description=(
            "Comma-separated URL path prefixes that require X-API-Key when API_KEY is set "
            "(e.g. /api/v3/admin). Empty = no HTTP API-key enforcement (JWT-only public clients). "
            "Env: API_KEY_REQUIRED_PATH_PREFIXES."
        ),
    )
    metrics_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("METRICS_ENABLED", "true").strip().lower() in ("1", "true", "yes")
        ),
        description="Enable Prometheus text exposition at GET /metrics. Env: METRICS_ENABLED.",
    )
    metrics_internal_auth: str = Field(
        default_factory=lambda: (
            (os.getenv("METRICS_INTERNAL_AUTH", "api_key") or "api_key").strip().lower()
        ),
        description=(
            "Protect /metrics: api_key (require X-API-Key when API_KEY set; else deny in hosted), "
            "loopback (only 127.0.0.1/::1), open (local/test only). Env: METRICS_INTERNAL_AUTH."
        ),
    )
    recovery_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("RECOVERY_ENABLED", "false").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "Enable automatic stale-job recovery scheduler (explicit in production). "
            "Env: RECOVERY_ENABLED."
        ),
    )
    recovery_interval_sec: int = Field(
        default_factory=lambda: int(os.getenv("RECOVERY_INTERVAL_SEC", "60")),
        description="Recovery poll interval seconds (>0). Env: RECOVERY_INTERVAL_SEC.",
        ge=1,
        le=3600,
    )
    recovery_batch_size: int = Field(
        default_factory=lambda: int(os.getenv("RECOVERY_BATCH_SIZE", "20")),
        description="Max jobs per recovery batch (1..200). Env: RECOVERY_BATCH_SIZE.",
        ge=1,
        le=200,
    )
    recovery_max_attempts: int = Field(
        default_factory=lambda: int(os.getenv("RECOVERY_MAX_ATTEMPTS", "3")),
        description="Max automatic recovery attempts per job lineage (>=1). Env: RECOVERY_MAX_ATTEMPTS.",
        ge=1,
        le=50,
    )
    metrics_max_series_per_metric: int = Field(
        default_factory=lambda: int(os.getenv("METRICS_MAX_SERIES_PER_METRIC", "500")),
        description="Max label-sets per metric before rejection. Env: METRICS_MAX_SERIES_PER_METRIC.",
        ge=1,
        le=10000,
    )
    embedded_worker_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("EMBEDDED_WORKER_ENABLED", "true").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "Enable the embedded background worker thread inside API process. "
            "Default true for local/dev; disable in production when running dedicated worker service. "
            "Env: EMBEDDED_WORKER_ENABLED."
        ),
    )
    worker_stale_running_timeout_sec: int = Field(
        default_factory=lambda: int(os.getenv("WORKER_STALE_RUNNING_TIMEOUT_SEC", "900")),
        ge=0,
        le=86400,
        description=(
            "When > 0, worker may reclaim stale RUNNING jobs older than this timeout by resetting them to QUEUED "
            "before claim. Set 0 to disable reclaim. Env: WORKER_STALE_RUNNING_TIMEOUT_SEC."
        ),
    )
    worker_stale_reclaim_interval_sec: float = Field(
        default_factory=lambda: float(
            os.getenv("WORKER_STALE_RECLAIM_INTERVAL_SEC", "5") or "5"
        ),
        ge=0.0,
        le=3600.0,
        description=(
            "Minimum seconds between stale-reclaim attempts on the claim path (reduces "
            "lock contention). 0 runs reclaim every poll. Env: WORKER_STALE_RECLAIM_INTERVAL_SEC."
        ),
    )
    job_lease_duration_sec: int = Field(
        default_factory=lambda: int(os.getenv("JOB_LEASE_DURATION_SEC", "60")),
        ge=10,
        le=3600,
        description=(
            "lease duration (seconds) granted on STARTING→RUNNING acquire/reacquire and "
            "extended on each renewal. Env: JOB_LEASE_DURATION_SEC."
        ),
    )
    job_lease_heartbeat_interval_sec: int = Field(
        default_factory=lambda: int(os.getenv("JOB_LEASE_HEARTBEAT_INTERVAL_SEC", "15")),
        ge=1,
        le=3600,
        description=(
            "interval (seconds) at which the worker renews its lease / heartbeat while "
            "running. Env: JOB_LEASE_HEARTBEAT_INTERVAL_SEC."
        ),
    )
    job_lease_renewal_safety_margin_sec: int = Field(
        default_factory=lambda: int(os.getenv("JOB_LEASE_RENEWAL_SAFETY_MARGIN_SEC", "20")),
        ge=0,
        le=3600,
        description=(
            "safety margin (seconds) subtracted from lease_duration when deciding renewal "
            "urgency (renew before expiry, not exactly at it). Env: JOB_LEASE_RENEWAL_SAFETY_MARGIN_SEC."
        ),
    )

    @model_validator(mode="after")
    def _validate_job_lease_timing(self) -> Self:
        duration = int(self.job_lease_duration_sec)
        heartbeat = int(self.job_lease_heartbeat_interval_sec)
        margin = int(self.job_lease_renewal_safety_margin_sec)
        if duration <= heartbeat + margin:
            raise ValueError(
                "JOB_LEASE_DURATION_SEC must be greater than "
                "JOB_LEASE_HEARTBEAT_INTERVAL_SEC + JOB_LEASE_RENEWAL_SAFETY_MARGIN_SEC "
                f"(got duration={duration}, heartbeat={heartbeat}, margin={margin})"
            )
        return self

    cors_allow_origins: str = Field(
        default_factory=lambda: (os.getenv("CORS_ALLOW_ORIGINS", "") or "").strip(),
        description=(
            "Comma-separated list of allowed CORS origins for the FastAPI server. "
            "If empty, the server falls back to localhost origins. Env: CORS_ALLOW_ORIGINS."
        ),
    )
    forwarded_trusted_hosts: str = Field(
        default_factory=lambda: (os.getenv("FORWARDED_TRUSTED_HOSTS", "") or "").strip(),
        description=(
            "If non-empty, enables uvicorn ProxyHeadersMiddleware so X-Forwarded-Proto / -For "
            "from a trusted reverse proxy (e.g. AWS ALB) adjust request scheme and client. "
            "Use * when the app only receives traffic from the load balancer (typical in ECS). "
            "Comma-separated IPs/CIDRs are supported; empty disables. Env: FORWARDED_TRUSTED_HOSTS."
        ),
    )


class ArtifactStorageSettings(BaseModel):
    model_config = {"extra": "forbid"}

    artifact_storage_provider: ArtifactStorageProvider = Field(
        default_factory=lambda: cast(
            ArtifactStorageProvider,
            (os.getenv("ARTIFACT_STORAGE_PROVIDER", "local") or "local").strip().lower(),
        ),
        description="Artifact storage provider: local | s3 | gcs. Env: ARTIFACT_STORAGE_PROVIDER.",
    )
    artifact_s3_bucket: str = Field(
        default_factory=lambda: (os.getenv("ARTIFACT_S3_BUCKET", "") or "").strip(),
        description="S3 bucket name for artifact storage when provider=s3. Env: ARTIFACT_S3_BUCKET.",
    )
    artifact_s3_region: str = Field(
        default_factory=lambda: (os.getenv("ARTIFACT_S3_REGION", "") or "").strip(),
        description="S3 region for artifact storage when provider=s3. Optional when AWS defaults are present.",
    )
    artifact_s3_prefix: str = Field(
        default_factory=lambda: (os.getenv("ARTIFACT_S3_PREFIX", "v3") or "v3").strip().strip("/"),
        description="S3 key prefix for artifact storage. Env: ARTIFACT_S3_PREFIX.",
    )
    artifact_s3_signed_url_ttl_sec: int = Field(
        default_factory=lambda: int(os.getenv("ARTIFACT_S3_SIGNED_URL_TTL_SEC", "900")),
        ge=30,
        le=86400,
        description="Signed URL TTL in seconds for S3 artifact URLs. Env: ARTIFACT_S3_SIGNED_URL_TTL_SEC.",
    )
    artifact_gcs_bucket: str = Field(
        default_factory=lambda: (os.getenv("GCS_BUCKET_NAME", "") or "").strip(),
        description="GCS bucket name for artifact storage when provider=gcs. Env: GCS_BUCKET_NAME.",
    )
    artifact_gcs_project_id: str = Field(
        default_factory=lambda: (os.getenv("GCS_PROJECT_ID", "") or "").strip(),
        description="Optional GCP project id for GCS client. Env: GCS_PROJECT_ID.",
    )
    artifact_gcs_prefix: str = Field(
        default_factory=lambda: (os.getenv("GCS_OBJECT_PREFIX", "v3") or "v3").strip().strip("/"),
        description="GCS object name prefix for artifact storage. Env: GCS_OBJECT_PREFIX.",
    )
    artifact_gcs_signed_url_ttl_sec: int = Field(
        default_factory=lambda: int(os.getenv("GCS_SIGNED_URL_TTL_SECONDS", "900")),
        ge=30,
        le=86400,
        description="Signed URL TTL in seconds for GCS artifact URLs. Env: GCS_SIGNED_URL_TTL_SECONDS.",
    )
    google_application_credentials: str = Field(
        default_factory=lambda: (os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "") or "").strip(),
        description=(
            "Path to GCP service account JSON for GCS (ADC). Env: GOOGLE_APPLICATION_CREDENTIALS."
        ),
    )
    artifact_storage_legacy_local_read_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("ARTIFACT_STORAGE_LEGACY_LOCAL_READ_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "During migration, allow legacy local-path reads for records without provider metadata. "
            "Env: ARTIFACT_STORAGE_LEGACY_LOCAL_READ_ENABLED."
        ),
    )
    slow_storage_fetch_warning_ms: int = Field(
        default_factory=lambda: int(os.getenv("SLOW_STORAGE_FETCH_WARNING_MS", "10000")),
        ge=1,
        le=600_000,
        description=(
            "Observability-only threshold (ms). When a storage get_object exceeds this, "
            "emit asset.storage_fetch_slow warning + metric. Does NOT cancel jobs or "
            "affect CODE_SCAN budgets. Env: SLOW_STORAGE_FETCH_WARNING_MS."
        ),
    )
    artifact_store_max_in_memory_get_bytes: int = Field(
        default_factory=lambda: int(
            os.getenv("ARTIFACT_STORE_MAX_IN_MEMORY_GET_BYTES", str(8 * 1024 * 1024))
        ),
        ge=64 * 1024,
        le=512 * 1024 * 1024,
        description=(
            "When loading artifact bytes in the API layer, objects larger than this use "
            "download-to-disk first instead of get_object buffering. Env: ARTIFACT_STORE_MAX_IN_MEMORY_GET_BYTES."
        ),
    )
    artifact_store_max_json_load_bytes: int = Field(
        default_factory=lambda: int(
            os.getenv("ARTIFACT_STORE_MAX_JSON_LOAD_BYTES", str(32 * 1024 * 1024))
        ),
        ge=64 * 1024,
        le=512 * 1024 * 1024,
        description=(
            "Max JSON artifact size (e.g. hybrid_report) loaded from object storage into memory. "
            "Env: ARTIFACT_STORE_MAX_JSON_LOAD_BYTES."
        ),
    )
    artifact_publication_max_attempts: int = Field(
        default_factory=lambda: int(os.getenv("ARTIFACT_PUBLICATION_MAX_ATTEMPTS", "5")),
        ge=1,
        le=20,
        description="Max publication attempts per artifact outbox row. Env: ARTIFACT_PUBLICATION_MAX_ATTEMPTS.",
    )
    artifact_publication_lease_seconds: int = Field(
        default_factory=lambda: int(os.getenv("ARTIFACT_PUBLICATION_LEASE_SECONDS", "120")),
        ge=10,
        le=3600,
        description="Claim lease duration for artifact publication dispatcher. Env: ARTIFACT_PUBLICATION_LEASE_SECONDS.",
    )
    artifact_publication_backoff_seconds: str = Field(
        default_factory=lambda: os.getenv(
            "ARTIFACT_PUBLICATION_BACKOFF_SECONDS", "0,30,120,600,1800"
        ),
        description="Comma-separated retry backoff seconds for artifact publication. Env: ARTIFACT_PUBLICATION_BACKOFF_SECONDS.",
    )
    artifact_publication_worker_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("ARTIFACT_PUBLICATION_WORKER_ENABLED", "false").lower()
            in ("1", "true", "yes")
        ),
        description="Enable autonomous artifact publication outbox worker. Env: ARTIFACT_PUBLICATION_WORKER_ENABLED.",
    )
    artifact_publication_poll_seconds: int = Field(
        default_factory=lambda: int(os.getenv("ARTIFACT_PUBLICATION_POLL_SECONDS", "5")),
        ge=1,
        le=3600,
        description="Poll interval for artifact publication worker. Env: ARTIFACT_PUBLICATION_POLL_SECONDS.",
    )
    artifact_publication_batch_size: int = Field(
        default_factory=lambda: int(os.getenv("ARTIFACT_PUBLICATION_BATCH_SIZE", "10")),
        ge=1,
        le=500,
        description="Max outbox rows claimed per worker poll. Env: ARTIFACT_PUBLICATION_BATCH_SIZE.",
    )
    artifact_staging_base_path: str = Field(
        default_factory=lambda: (
            os.getenv("ARTIFACT_STAGING_BASE_PATH", "data/artifact-staging")
            or "data/artifact-staging"
        ).strip(),
        description="Filesystem root for durable artifact staging bytes. Env: ARTIFACT_STAGING_BASE_PATH.",
    )

    @staticmethod
    def parse_backoff_seconds(raw: str) -> tuple[int, ...]:
        parts = [p.strip() for p in (raw or "").split(",") if p.strip()]
        if not parts:
            return (0, 30, 120, 600, 1800)
        return tuple(max(0, int(p)) for p in parts)

    @field_validator("artifact_storage_provider", mode="before")
    @classmethod
    def normalize_artifact_storage_provider(cls, v: object) -> str:
        return (str(v or "local")).strip().lower()

    @model_validator(mode="after")
    def validate_remote_artifact_storage_when_provider_requires(self) -> Self:
        if self.artifact_storage_provider == "s3" and not (self.artifact_s3_bucket or "").strip():
            raise ValueError("artifact_s3_bucket is required when artifact_storage_provider=s3")
        if self.artifact_storage_provider == "gcs" and not (self.artifact_gcs_bucket or "").strip():
            raise ValueError("artifact_gcs_bucket is required when artifact_storage_provider=gcs")

        from pathlib import Path as _Path

        from src.env_settings.parsing import resolve_google_application_credentials_path

        raw_creds = (self.google_application_credentials or "").strip()
        creds_path = resolve_google_application_credentials_path(raw_creds) if raw_creds else ""
        if self.artifact_storage_provider == "gcs" and creds_path:
            if not _Path(creds_path).is_file():
                raise ValueError(
                    "google_application_credentials must point to an existing file "
                    f"when set (got {raw_creds!r}; for local dev use secrets/gcp-service-account.json "
                    "or keep /app/secrets/... with repo secrets/ present)"
                )
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = creds_path
        return self


class LimitsAndSchemaSettings(BaseModel):
    model_config = {"extra": "forbid"}

    v3_positions_aisle_raw_cap: int = Field(
        default_factory=lambda: int(os.getenv("V3_POSITIONS_AISLE_RAW_CAP", "2000")),
        ge=50,
        le=100_000,
        description=(
            "v3: max raw position rows loaded per aisle before SKU consolidation for GET .../positions. "
            "Pagination and sort apply after consolidation; totals are incomplete when this cap is hit "
            "(see raw_fetch_truncated on the list response). Env: V3_POSITIONS_AISLE_RAW_CAP."
        ),
    )
    max_files_per_upload_request: int = Field(
        default_factory=lambda: int(os.getenv("MAX_FILES_PER_UPLOAD_REQUEST", "10")),
        ge=1,
        le=50,
        description=(
            "Max files per multipart upload request (aisle assets + capture staging). "
            "Total selection may exceed this via frontend batching. Env: MAX_FILES_PER_UPLOAD_REQUEST."
        ),
    )
    max_upload_file_size_mb: int = Field(
        default_factory=lambda: int(
            os.getenv("MAX_UPLOAD_FILE_SIZE_MB") or os.getenv("MAX_UPLOAD_SIZE_MB") or "500"
        ),
        ge=1,
        le=2048,
        description=(
            "Max size per uploaded file in MB. Env: MAX_UPLOAD_FILE_SIZE_MB "
            "(fallback MAX_UPLOAD_SIZE_MB for backward compatibility). Default 500 (historical)."
        ),
    )
    max_upload_request_size_mb: int = Field(
        default_factory=lambda: int(os.getenv("MAX_UPLOAD_REQUEST_SIZE_MB", "1024")),
        ge=1,
        le=2048,
        description=(
            "Max total decoded bytes per multipart upload request in MB. Must be >= "
            "max_upload_file_size_mb. Env: MAX_UPLOAD_REQUEST_SIZE_MB. Default 1024 (historical). "
            "Align reverse-proxy client_max_body_size."
        ),
    )
    # Backward-compatible alias used by older call sites / deps wiring.
    max_upload_size_mb: int = Field(
        default_factory=lambda: int(
            os.getenv("MAX_UPLOAD_FILE_SIZE_MB") or os.getenv("MAX_UPLOAD_SIZE_MB") or "500"
        ),
        ge=1,
        le=2048,
        description="Alias of max_upload_file_size_mb (legacy name).",
    )
    upload_batch_concurrency: int = Field(
        default_factory=lambda: int(os.getenv("UPLOAD_BATCH_CONCURRENCY", "2")),
        ge=1,
        le=20,
        description=(
            "Advisory concurrent-request hint for upload clients (server does not enforce). "
            "Env: UPLOAD_BATCH_CONCURRENCY."
        ),
    )
    upload_retry_attempts: int = Field(
        default_factory=lambda: int(os.getenv("UPLOAD_RETRY_ATTEMPTS", "3")),
        ge=0,
        le=10,
        description=(
            "Advisory hint for upload clients: number of **additional** retries after the "
            "initial attempt (server does not enforce). 0 = one request total; 3 = up to four "
            "requests. Env: UPLOAD_RETRY_ATTEMPTS."
        ),
    )
    upload_retry_base_delay_ms: int = Field(
        default_factory=lambda: int(os.getenv("UPLOAD_RETRY_BASE_DELAY_MS", "1000")),
        ge=0,
        le=60_000,
        description=(
            "Advisory base backoff delay (ms) hint for upload client retries (server does not "
            "enforce). Env: UPLOAD_RETRY_BASE_DELAY_MS."
        ),
    )
    db_schema_guard_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("DB_SCHEMA_GUARD_ENABLED", "true").strip().lower() in ("1", "true", "yes")
        ),
        description="Enable schema compatibility checks at startup/readiness. Env: DB_SCHEMA_GUARD_ENABLED.",
    )
    db_schema_guard_block_startup: bool = Field(
        default_factory=lambda: (
            os.getenv("DB_SCHEMA_GUARD_BLOCK_STARTUP", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description="Fail app startup when schema is incompatible. Env: DB_SCHEMA_GUARD_BLOCK_STARTUP.",
    )
    db_schema_service_name: str = Field(
        default_factory=lambda: (
            os.getenv("DB_SCHEMA_SERVICE_NAME", "inventory-api") or "inventory-api"
        ).strip(),
        description="Logical service key used in schema_migrations. Env: DB_SCHEMA_SERVICE_NAME.",
    )
    db_schema_required_version: str | None = Field(
        default_factory=lambda: (os.getenv("DB_SCHEMA_REQUIRED_VERSION") or "").strip() or None,
        description="Optional required schema version override. If unset, latest local migration version is required.",
    )
    db_schema_migration_lock_timeout_sec: int = Field(
        default_factory=lambda: int(os.getenv("DB_SCHEMA_MIGRATION_LOCK_TIMEOUT_SEC", "60")),
        ge=1,
        le=3600,
        description="Lock timeout for migration execution in seconds. Env: DB_SCHEMA_MIGRATION_LOCK_TIMEOUT_SEC.",
    )
    deployment_id: str | None = Field(
        default_factory=lambda: (os.getenv("DEPLOYMENT_ID") or "").strip() or None,
        description="Deployment identifier used to annotate migration history. Env: DEPLOYMENT_ID.",
    )
    code_scan_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("CODE_SCAN_ENABLED", "true").strip().lower() in ("1", "true", "yes")
        ),
        description="Enable aisle QR/barcode code scan API. Env: CODE_SCAN_ENABLED.",
    )
    server_csv_import_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_CSV_IMPORT_ENABLED", "false").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "enable versioned local CSV inventory imports. "
            "Default false. Env: SERVER_CSV_IMPORT_ENABLED."
        ),
    )
    server_csv_import_max_bytes: int = Field(
        default_factory=lambda: int(os.getenv("SERVER_CSV_IMPORT_MAX_BYTES", str(5 * 1024 * 1024))),
        ge=1,
        description=(
            "Maximum local CSV request/file size in bytes. Env: SERVER_CSV_IMPORT_MAX_BYTES."
        ),
    )
    server_local_inventory_package_enabled: bool = Field(
        default_factory=lambda: (
            (
                os.getenv("SERVER_LOCAL_INVENTORY_PACKAGE_ENABLED", "").strip().lower()
                in ("1", "true", "yes")
            )
            if (os.getenv("SERVER_LOCAL_INVENTORY_PACKAGE_ENABLED") or "").strip()
            else (
                os.getenv("SERVER_CSV_IMPORT_ENABLED", "false").strip().lower()
                in ("1", "true", "yes")
            )
        ),
        description=(
            "Enable ZIP local inventory package import (CSV + photos). "
            "Defaults to SERVER_CSV_IMPORT_ENABLED when unset. "
            "Env: SERVER_LOCAL_INVENTORY_PACKAGE_ENABLED."
        ),
    )
    server_local_inventory_package_max_bytes: int = Field(
        default_factory=lambda: int(
            os.getenv(
                "SERVER_LOCAL_INVENTORY_PACKAGE_MAX_BYTES",
                str(200 * 1024 * 1024),
            )
        ),
        ge=1,
        description=(
            "Maximum local inventory ZIP package size in bytes. "
            "Env: SERVER_LOCAL_INVENTORY_PACKAGE_MAX_BYTES."
        ),
    )
    local_csv_import_recovery_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("LOCAL_CSV_IMPORT_RECOVERY_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Enable durable recovery for stuck local CSV / package import materialization. "
            "Default false. Env: LOCAL_CSV_IMPORT_RECOVERY_ENABLED."
        ),
    )
    local_csv_import_recovery_interval_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("LOCAL_CSV_IMPORT_RECOVERY_INTERVAL_SEC", "60") or "60"
        ),
        ge=1,
        le=3600,
    )
    local_csv_import_recovery_batch_size: int = Field(
        default_factory=lambda: int(
            os.getenv("LOCAL_CSV_IMPORT_RECOVERY_BATCH_SIZE", "20") or "20"
        ),
        ge=1,
        le=1000,
    )
    local_csv_import_recovery_max_attempts: int = Field(
        default_factory=lambda: int(
            os.getenv("LOCAL_CSV_IMPORT_RECOVERY_MAX_ATTEMPTS", "5") or "5"
        ),
        ge=1,
        le=100,
    )
    local_csv_import_recovery_lease_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("LOCAL_CSV_IMPORT_RECOVERY_LEASE_SEC", "120") or "120"
        ),
        ge=5,
        le=3600,
    )
    local_csv_import_recovery_backoff_base_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("LOCAL_CSV_IMPORT_RECOVERY_BACKOFF_BASE_SEC", "60") or "60"
        ),
        ge=1,
        le=86400,
    )
    local_csv_import_recovery_backoff_max_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("LOCAL_CSV_IMPORT_RECOVERY_BACKOFF_MAX_SEC", "3600") or "3600"
        ),
        ge=1,
        le=604800,
    )
    server_dinamic_scanner_txt_import_enabled: bool = Field(
        default_factory=lambda: (
            (
                os.getenv("SERVER_DINAMIC_SCANNER_TXT_IMPORT_ENABLED", "").strip().lower()
                in ("1", "true", "yes")
            )
            if (os.getenv("SERVER_DINAMIC_SCANNER_TXT_IMPORT_ENABLED") or "").strip()
            else (
                os.getenv("SERVER_LOCAL_INVENTORY_PACKAGE_ENABLED", "").strip().lower()
                in ("1", "true", "yes")
            )
            if (os.getenv("SERVER_LOCAL_INVENTORY_PACKAGE_ENABLED") or "").strip()
            else (
                os.getenv("SERVER_CSV_IMPORT_ENABLED", "false").strip().lower()
                in ("1", "true", "yes")
            )
        ),
        description=(
            "Enable Dinamic Scanner TXT aisle import (no images). "
            "Defaults to SERVER_LOCAL_INVENTORY_PACKAGE_ENABLED or SERVER_CSV_IMPORT_ENABLED. "
            "Env: SERVER_DINAMIC_SCANNER_TXT_IMPORT_ENABLED."
        ),
    )
    server_dinamic_scanner_txt_import_max_bytes: int = Field(
        default_factory=lambda: int(
            os.getenv(
                "SERVER_DINAMIC_SCANNER_TXT_IMPORT_MAX_BYTES",
                str(5 * 1024 * 1024),
            )
        ),
        ge=1,
        description=(
            "Maximum Dinamic Scanner TXT file size in bytes. "
            "Env: SERVER_DINAMIC_SCANNER_TXT_IMPORT_MAX_BYTES."
        ),
    )
    server_dinamic_scanner_txt_max_lines: int = Field(
        default_factory=lambda: int(os.getenv("SERVER_DINAMIC_SCANNER_TXT_MAX_LINES", "50000")),
        ge=1,
        description="Maximum lines per TXT file. Env: SERVER_DINAMIC_SCANNER_TXT_MAX_LINES.",
    )
    server_dinamic_scanner_txt_max_line_length: int = Field(
        default_factory=lambda: int(os.getenv("SERVER_DINAMIC_SCANNER_TXT_MAX_LINE_LENGTH", "512")),
        ge=1,
        description=(
            "Maximum characters per TXT line. Env: SERVER_DINAMIC_SCANNER_TXT_MAX_LINE_LENGTH."
        ),
    )
    server_preliminary_detection_ingest_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_PRELIMINARY_DETECTION_INGEST", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Accept mobile preliminary CODE_SCAN drafts. Position writes remain separately "
            "gated by POSITION_AUTO_MATERIALIZATION_ENABLED. Default false. "
            "Env: SERVER_PRELIMINARY_DETECTION_INGEST."
        ),
    )
    server_preliminary_reconciliation_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_PRELIMINARY_RECONCILIATION", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "compare local preliminary drafts vs remote asset results. "
            "Default false. Read-only / no new productive auto-reconcile when authoritative "
            "local ingest is enabled. Env: SERVER_PRELIMINARY_RECONCILIATION."
        ),
    )
    preliminary_reconciliation_metrics_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PRELIMINARY_RECONCILIATION_METRICS", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "emit aggregate server-agreement metrics for reconciliations. "
            "Default false. Prefer authoritative local CODE_SCAN path. "
            "Env: PRELIMINARY_RECONCILIATION_METRICS."
        ),
    )
    server_authoritative_local_code_scan_ingest_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_AUTHORITATIVE_LOCAL_CODE_SCAN_INGEST", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Intermediate: accept operator-confirmed local CODE_SCAN as authoritative. "
            "Default false. Env: SERVER_AUTHORITATIVE_LOCAL_CODE_SCAN_INGEST."
        ),
    )
    server_skip_remote_code_scan_for_local_authority: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_SKIP_REMOTE_CODE_SCAN_FOR_LOCAL_AUTHORITY", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Intermediate: at /process apply authoritative local results and skip remote "
            "CODE_SCAN for those assets. Default false. "
            "Must be true when SERVER_AUTHORITATIVE_LOCAL_CODE_SCAN_INGEST is true. "
            "Env: SERVER_SKIP_REMOTE_CODE_SCAN_FOR_LOCAL_AUTHORITY."
        ),
    )
    server_authoritative_aisle_finalization_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_AUTHORITATIVE_AISLE_FINALIZATION", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "enable GET authoritative-readiness and POST finalize-authoritative. "
            "Default false. Env: SERVER_AUTHORITATIVE_AISLE_FINALIZATION."
        ),
    )
    server_server_reprocess_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_SERVER_REPROCESS", "false").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "enable POST/GET server-reprocess (proposal runs; no overwrite). "
            "Default false. Env: SERVER_SERVER_REPROCESS."
        ),
    )
    server_server_reprocess_adoption_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_SERVER_REPROCESS_ADOPTION", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "enable POST server-reprocess/{run_id}/adopt. "
            "Default false. Env: SERVER_SERVER_REPROCESS_ADOPTION."
        ),
    )
    server_reprocess_worker_token: str = Field(
        default_factory=lambda: (os.getenv("SERVER_REPROCESS_WORKER_TOKEN", "") or "").strip(),
        description=(
            "shared secret for X-Dinamic-Internal-Worker on /server-reprocess/*/execute. "
            "Empty disables the execute endpoint. Env: SERVER_REPROCESS_WORKER_TOKEN."
        ),
    )
    server_aisle_revisions_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_AISLE_REVISIONS", "false").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "enable aisle revision create/edit/apply/history. "
            "Default false. Env: SERVER_AISLE_REVISIONS."
        ),
    )
    server_aisle_rollback_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SERVER_AISLE_ROLLBACK", "false").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "enable POST .../rollback (requires SERVER_AISLE_REVISIONS). "
            "Default false. Env: SERVER_AISLE_ROLLBACK."
        ),
    )

    @model_validator(mode="after")
    def validate_authoritative_local_flag_matrix(self) -> Self:
        """ingest=true requires skip=true (fail-closed; no remote fallback after local)."""
        ingest = bool(getattr(self, "server_authoritative_local_code_scan_ingest_enabled", False))
        skip = bool(getattr(self, "server_skip_remote_code_scan_for_local_authority", False))
        if ingest and not skip:
            raise ValueError(
                "Invalid authoritative local CODE_SCAN config: "
                "SERVER_AUTHORITATIVE_LOCAL_CODE_SCAN_INGEST=true requires "
                "SERVER_SKIP_REMOTE_CODE_SCAN_FOR_LOCAL_AUTHORITY=true "
                "(fail-closed; no remote CODE_SCAN fallback)."
            )
        if (
            self.local_csv_import_recovery_backoff_max_sec
            < self.local_csv_import_recovery_backoff_base_sec
        ):
            raise ValueError(
                "LOCAL_CSV_IMPORT_RECOVERY_BACKOFF_MAX_SEC must be >= "
                "LOCAL_CSV_IMPORT_RECOVERY_BACKOFF_BASE_SEC"
            )
        return self

    aisle_identification_pipeline_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("AISLE_IDENTIFICATION_PIPELINE_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "aisle identification pipeline flag. When false, processing stays on the "
            "legacy LLM path unchanged. When true, modes are resolved and snapshotted "
            "but all modes still execute LEGACY_LLM_TEMPORARY. "
            "Env: AISLE_IDENTIFICATION_PIPELINE_ENABLED (default false)."
        ),
    )
    image_processing_orchestrator_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("IMAGE_PROCESSING_ORCHESTRATOR_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "enable AisleProcessingOrchestrator around process_aisle jobs. "
            "When false, the worker uses the exact pre-legacy path. "
            "Env: IMAGE_PROCESSING_ORCHESTRATOR_ENABLED (default false)."
        ),
    )
    processing_attempts_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_ATTEMPTS_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "persist ProcessingAttempt rows when the image orchestrator runs. "
            "Env: PROCESSING_ATTEMPTS_ENABLED (default false)."
        ),
    )
    max_image_processing_concurrency: int = Field(
        default_factory=lambda: int(os.getenv("MAX_IMAGE_PROCESSING_CONCURRENCY", "1")),
        ge=1,
        le=32,
        description=(
            "SINGLE_ASSET concurrency for CODE_SCAN per-image processing (ThreadPool "
            "max_workers). Not applied to the AISLE_BATCH legacy path: physical LLM "
            "execution remains one batch call regardless of this value. Must be >= 1. "
            "Production recommendation remains 1 until SQL concurrency tests pass; values > 1 "
            "require per-UoW connections (ManualImageResultUnitOfWorkFactory creates its own "
            "connection per `with uow`). Env: MAX_IMAGE_PROCESSING_CONCURRENCY."
        ),
    )
    code_scan_processing_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("CODE_SCAN_PROCESSING_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "when true, CODE_SCAN identification mode snapshots and runs the real "
            "per-image QR/barcode strategy. When false (default), CODE_SCAN keeps "
            "LEGACY_LLM_TEMPORARY / LEGACY_LLM for gradual rollout and rollback. "
            "Env: CODE_SCAN_PROCESSING_ENABLED."
        ),
    )
    code_scan_max_image_side: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_MAX_IMAGE_SIDE", "2048")),
        ge=256,
        le=8192,
        description=(
            "max longest side (px) for images before code scanning (downscaled if "
            "larger). Env: CODE_SCAN_MAX_IMAGE_SIDE."
        ),
    )
    code_scan_timeout_seconds: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_TIMEOUT_SECONDS", "15")),
        ge=1,
        le=300,
        description=(
            "DEPRECATED alias of CODE_SCAN_VARIANTS_BUDGET_SECONDS (kept for one release). "
            "Env: CODE_SCAN_TIMEOUT_SECONDS."
        ),
    )
    code_scan_variants_budget_seconds: int = Field(
        default_factory=lambda: int(
            os.getenv("CODE_SCAN_VARIANTS_BUDGET_SECONDS")
            or os.getenv("CODE_SCAN_TIMEOUT_SECONDS")
            or "15"
        ),
        ge=1,
        le=300,
        description=(
            "Budget (seconds) for image preparation and barcode decode variants AFTER "
            "source bytes are loaded. Checked cooperatively between prepare/variant steps; "
            "does NOT interrupt a blocked native pyzbar decode already in progress. Does NOT "
            "cover storage/source load time. Prefer this over deprecated "
            "CODE_SCAN_TIMEOUT_SECONDS. "
            "Env: CODE_SCAN_VARIANTS_BUDGET_SECONDS (alias: CODE_SCAN_TIMEOUT_SECONDS)."
        ),
    )
    code_scan_enable_rotations: bool = Field(
        default_factory=lambda: (
            os.getenv("CODE_SCAN_ENABLE_ROTATIONS", "true").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "when true, always attempt rotated variants (90/180/270) up to "
            "CODE_SCAN_MAX_VARIANTS after the base (0°) pass, so labels only readable at "
            "another orientation are not lost after a partial 0° hit. "
            "Env: CODE_SCAN_ENABLE_ROTATIONS."
        ),
    )
    code_scan_enable_preprocessing: bool = Field(
        default_factory=lambda: (
            os.getenv("CODE_SCAN_ENABLE_PREPROCESSING", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "reserved image preprocessing (grayscale/contrast) before scanning. "
            "Kept simple (off) for the MVP. Env: CODE_SCAN_ENABLE_PREPROCESSING."
        ),
    )
    code_scan_max_variants: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_MAX_VARIANTS", "4")),
        ge=1,
        le=8,
        description=(
            "max scan variants attempted per image (0/90/180/270 when rotations on). "
            "Env: CODE_SCAN_MAX_VARIANTS."
        ),
    )
    code_scan_max_candidates_per_asset: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_MAX_CANDIDATES_PER_ASSET", "24")),
        ge=1,
        le=64,
        description=(
            "D1: max decoded barcode/QR candidates retained per source asset during code scan. "
            "Budget must cover multi-sticker scenes (each sticker ≈ QR D1 + Code128, plus "
            "optional POSITION QR). Default 24. Env: CODE_SCAN_MAX_CANDIDATES_PER_ASSET."
        ),
    )
    code_scan_quantity_max: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_QUANTITY_MAX", "99999999")),
        ge=1,
        le=999_999_999,
        description=(
            "max accepted positive-integer quantity parsed from a label payload. "
            "Values above this mark the asset PENDING_MANUAL_REVIEW. Env: CODE_SCAN_QUANTITY_MAX."
        ),
    )
    code_scan_allow_decimal_quantity: bool = Field(
        default_factory=lambda: (
            os.getenv("CODE_SCAN_ALLOW_DECIMAL_QUANTITY", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "whether decimal quantities are accepted. MVP keeps this false (positive "
            "integers only). Env: CODE_SCAN_ALLOW_DECIMAL_QUANTITY."
        ),
    )
    code_scan_max_technical_attempts: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_MAX_TECHNICAL_ATTEMPTS", "2")),
        ge=1,
        le=10,
        description=(
            "max technical retries for one asset scan on transient scanner errors. "
            "Env: CODE_SCAN_MAX_TECHNICAL_ATTEMPTS."
        ),
    )
    image_processing_batch_lease_seconds: int = Field(
        default_factory=lambda: int(os.getenv("IMAGE_PROCESSING_BATCH_LEASE_SECONDS", "900")),
        ge=30,
        le=7200,
        description=(
            "corrections: JobProcessingLease duration for one AISLE_BATCH physical "
            "run (job_id, strategy, execution_scope). A concurrent worker that fails to acquire "
            "the lease skips the provider call entirely. Env: IMAGE_PROCESSING_BATCH_LEASE_SECONDS."
        ),
    )
    image_processing_abandoned_ttl_seconds: int = Field(
        default_factory=lambda: int(os.getenv("IMAGE_PROCESSING_ABANDONED_TTL_SECONDS", "900")),
        ge=30,
        le=7200,
        description=(
            "corrections: age (seconds, based on updated_at/lease_expires_at) after "
            "which a PROCESSING asset state, its owning lease, and any STARTED attempts are "
            "considered abandoned and recovered back to PENDING/AVAILABLE. "
            "Env: IMAGE_PROCESSING_ABANDONED_TTL_SECONDS."
        ),
    )
    code_scan_max_assets_per_run: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_MAX_ASSETS_PER_RUN", "50")),
        ge=1,
        le=500,
        description="Max source assets processed per code scan run. Env: CODE_SCAN_MAX_ASSETS_PER_RUN.",
    )
    code_scan_max_decoded_payload_length: int = Field(
        default_factory=lambda: int(os.getenv("CODE_SCAN_MAX_DECODED_PAYLOAD_LENGTH", "8192")),
        ge=32,
        le=65536,
        description=(
            "Max normalized code value length accepted per detection. "
            "Env: CODE_SCAN_MAX_DECODED_PAYLOAD_LENGTH."
        ),
    )
    internal_ocr_processing_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("INTERNAL_OCR_PROCESSING_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "when true, INTERNAL_OCR identification mode snapshots and runs the real "
            "local OCR strategy. When false (default), INTERNAL_OCR keeps LEGACY_LLM_TEMPORARY. "
            "Env: INTERNAL_OCR_PROCESSING_ENABLED."
        ),
    )
    internal_ocr_engine: str = Field(
        default_factory=lambda: (
            (os.getenv("INTERNAL_OCR_ENGINE", "tesseract") or "tesseract").strip().lower()
        ),
        description="OCR engine key (only tesseract supported). Env: INTERNAL_OCR_ENGINE.",
    )
    internal_ocr_language: str = Field(
        default_factory=lambda: (
            os.getenv("INTERNAL_OCR_LANGUAGE", "spa+eng") or "spa+eng"
        ).strip(),
        description="Tesseract language pack(s). Env: INTERNAL_OCR_LANGUAGE.",
    )
    internal_ocr_max_variants: int = Field(
        default_factory=lambda: int(os.getenv("INTERNAL_OCR_MAX_VARIANTS", "3")),
        ge=1,
        le=6,
        description="Max preprocessing variants per image. Env: INTERNAL_OCR_MAX_VARIANTS.",
    )
    internal_ocr_timeout_seconds: int = Field(
        default_factory=lambda: int(os.getenv("INTERNAL_OCR_TIMEOUT_SECONDS", "20")),
        ge=1,
        le=300,
        description=(
            "Per-asset wall-clock budget; each Tesseract call uses a real subprocess timeout. "
            "Env: INTERNAL_OCR_TIMEOUT_SECONDS."
        ),
    )
    internal_ocr_max_image_dimension: int = Field(
        default_factory=lambda: int(os.getenv("INTERNAL_OCR_MAX_IMAGE_DIMENSION", "2048")),
        ge=256,
        le=8192,
        description="Max longest image side before OCR. Env: INTERNAL_OCR_MAX_IMAGE_DIMENSION.",
    )
    max_internal_image_processing_concurrency: int = Field(
        default_factory=lambda: int(os.getenv("MAX_INTERNAL_IMAGE_PROCESSING_CONCURRENCY", "1")),
        ge=1,
        le=16,
        description=(
            "ThreadPool concurrency for INTERNAL_OCR (independent of CODE_SCAN). "
            "Env: MAX_INTERNAL_IMAGE_PROCESSING_CONCURRENCY."
        ),
    )
    internal_ocr_quantity_max: int = Field(
        default_factory=lambda: int(os.getenv("INTERNAL_OCR_QUANTITY_MAX", "99999999")),
        ge=1,
        description="Max accepted quantity for OCR. Env: INTERNAL_OCR_QUANTITY_MAX.",
    )
    internal_ocr_prefer_ean_as_internal_code: bool = Field(
        default_factory=lambda: (
            os.getenv("INTERNAL_OCR_PREFER_EAN_AS_INTERNAL_CODE", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "DEPRECATED global default for clients without a profile. Prefer "
            "INTERNAL_OCR_EAN_FIRST_CLIENT_IDS for per-client EAN→internal_code rules. "
            "superseded by supplier extraction profiles when "
            "CLIENT_EXTRACTION_PROFILES_ENABLED + PROFILE_AWARE_VALIDATION_ENABLED. "
            "Env: INTERNAL_OCR_PREFER_EAN_AS_INTERNAL_CODE."
        ),
    )
    internal_ocr_ean_first_client_ids: str = Field(
        default_factory=lambda: (os.getenv("INTERNAL_OCR_EAN_FIRST_CLIENT_IDS", "") or "").strip(),
        description=(
            "Comma-separated client UUIDs that map EAN→internal_code when present "
            "(MASOL-style without hardcoding client names). "
            "DEPRECATED when supplier extraction profiles drive validation. "
            "Env: INTERNAL_OCR_EAN_FIRST_CLIENT_IDS."
        ),
    )
    internal_ocr_min_aggregate_confidence: float | None = Field(
        default_factory=lambda: (
            float(raw)
            if (raw := os.getenv("INTERNAL_OCR_MIN_AGGREGATE_CONFIDENCE")) and raw.strip()
            else None
        ),
        description=(
            "When set (0-100), OCR results with aggregate confidence below this threshold "
            "become PENDING_MANUAL_REVIEW instead of RESOLVED_INTERNAL. "
            "Env: INTERNAL_OCR_MIN_AGGREGATE_CONFIDENCE (empty = disabled)."
        ),
    )
    internal_ocr_enable_deskew: bool = Field(
        default_factory=lambda: (
            os.getenv("INTERNAL_OCR_ENABLE_DESKEW", "false").strip().lower() in ("1", "true", "yes")
        ),
        description="Include deskew as an OCR preprocessing variant. Env: INTERNAL_OCR_ENABLE_DESKEW.",
    )
    ocr_label_detection_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("OCR_LABEL_DETECTION_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, INTERNAL_OCR runs LabelRegionDetector before high-quality OCR. "
            "Default false (rollback-safe). Env: OCR_LABEL_DETECTION_ENABLED."
        ),
    )
    ocr_diagnostic_evidence_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("OCR_DIAGNOSTIC_EVIDENCE_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, persist expanded OCR diagnostic evidence fields. "
            "Default false. Env: OCR_DIAGNOSTIC_EVIDENCE_ENABLED."
        ),
    )
    ocr_profile_test_tool_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("OCR_PROFILE_TEST_TOOL_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, enable POST .../extraction-profiles/test diagnostic endpoint. "
            "Default false. Env: OCR_PROFILE_TEST_TOOL_ENABLED."
        ),
    )
    external_fallback_per_image_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("EXTERNAL_FALLBACK_PER_IMAGE_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, CODE_SCAN jobs may run Vision (EXTERNAL_PROVIDER) after an "
            "unresolved internal pass (mode: EXTERNAL_FALLBACK_MODE). "
            "For CODE_SCAN, Vision also enables when CODE_SCAN_VISION_FALLBACK_ENABLED "
            "is true (default) and provider+model are set. Env: EXTERNAL_FALLBACK_PER_IMAGE_ENABLED."
        ),
    )
    code_scan_vision_fallback_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("CODE_SCAN_VISION_FALLBACK_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true (default), CODE_SCAN jobs auto-enable Vision fallback if "
            "EXTERNAL_FALLBACK_PROVIDER and EXTERNAL_FALLBACK_MODEL are configured. "
            "Set false to force CODE_SCAN-only (no Vision) unless "
            "EXTERNAL_FALLBACK_PER_IMAGE_ENABLED=true. Env: CODE_SCAN_VISION_FALLBACK_ENABLED."
        ),
    )
    external_fallback_mode: str = Field(
        default_factory=lambda: (
            os.getenv("EXTERNAL_FALLBACK_MODE", "GLOBAL_BATCH") or "GLOBAL_BATCH"
        ).strip(),
        description=(
            "How external fallback runs when enabled: GLOBAL_BATCH (default, one hybrid "
            "call for the aisle/job) or PER_ASSET (deprecated temporary rollback). "
            "Unknown values fail closed. Env: EXTERNAL_FALLBACK_MODE."
        ),
    )
    external_fallback_ambiguous_internal_code_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("EXTERNAL_FALLBACK_AMBIGUOUS_INTERNAL_CODE_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, AMBIGUOUS_INTERNAL_CODE internal results may call external "
            "fallback (snapshotted at job create). Default false. "
            "Env: EXTERNAL_FALLBACK_AMBIGUOUS_INTERNAL_CODE_ENABLED."
        ),
    )
    job_startup_progress_timeout_seconds: float = Field(
        default_factory=lambda: float(
            os.getenv("JOB_STARTUP_PROGRESS_TIMEOUT_SECONDS", "120") or "120"
        ),
        description=(
            "Fail RUNNING jobs stuck at current_substep=startup_confirmed after this "
            "many seconds (heartbeat alone is not progress). 0 disables. "
            "Env: JOB_STARTUP_PROGRESS_TIMEOUT_SECONDS."
        ),
    )
    client_extraction_profiles_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("CLIENT_EXTRACTION_PROFILES_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "enable versioned supplier extraction profiles (admin + job snapshot). "
            "Default false. Env: CLIENT_EXTRACTION_PROFILES_ENABLED."
        ),
    )
    profile_aware_validation_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PROFILE_AWARE_VALIDATION_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "when true, CODE_SCAN/INTERNAL_OCR/EXTERNAL use snapshotted supplier "
            "extraction profile for priorities/validation. Default false. "
            "Env: PROFILE_AWARE_VALIDATION_ENABLED."
        ),
    )
    reference_template_annotations_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("REFERENCE_TEMPLATE_ANNOTATIONS_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "enable spatial annotations on supplier reference images as OCR hints. "
            "Default false. Env: REFERENCE_TEMPLATE_ANNOTATIONS_ENABLED."
        ),
    )
    processing_observability_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_OBSERVABILITY_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "enable per-image operational processing UX and read APIs. "
            "Default false. Env: PROCESSING_OBSERVABILITY_ENABLED."
        ),
    )
    processing_asset_logs_ui_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_ASSET_LOGS_UI_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "show structured processing events timeline in UI. "
            "Default false. Env: PROCESSING_ASSET_LOGS_UI_ENABLED."
        ),
    )
    processing_asset_reprocess_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_ASSET_REPROCESS_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "allow per-asset reprocess mutations. "
            "Default false. Env: PROCESSING_ASSET_REPROCESS_ENABLED."
        ),
    )
    processing_manual_actions_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_MANUAL_ACTIONS_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "allow invalidate / enhanced manual actions from processing UX. "
            "Default false. Env: PROCESSING_MANUAL_ACTIONS_ENABLED."
        ),
    )
    processing_events_persistence_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("PROCESSING_EVENTS_PERSISTENCE_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "persist operational ProcessingEvent rows. "
            "Default false. Env: PROCESSING_EVENTS_PERSISTENCE_ENABLED."
        ),
    )
    external_fallback_provider: str = Field(
        default_factory=lambda: (os.getenv("EXTERNAL_FALLBACK_PROVIDER", "") or "").strip().lower(),
        description=(
            "primary external provider key (gemini|openai|claude|deepseek). "
            "Required when EXTERNAL_FALLBACK_PER_IMAGE_ENABLED=true; no silent default. "
            "Env: EXTERNAL_FALLBACK_PROVIDER."
        ),
    )
    external_fallback_model: str = Field(
        default_factory=lambda: (os.getenv("EXTERNAL_FALLBACK_MODEL", "") or "").strip(),
        description="model override for the primary provider. Env: EXTERNAL_FALLBACK_MODEL.",
    )
    max_external_fallback_concurrency: int = Field(
        default_factory=lambda: int(os.getenv("MAX_EXTERNAL_FALLBACK_CONCURRENCY", "1")),
        ge=1,
        le=16,
        description=(
            "process-local concurrency for external provider calls (independent of "
            "internal SINGLE_ASSET pools). Env: MAX_EXTERNAL_FALLBACK_CONCURRENCY."
        ),
    )
    external_fallback_timeout_seconds: float = Field(
        default_factory=lambda: float(os.getenv("EXTERNAL_FALLBACK_TIMEOUT_SECONDS", "60")),
        ge=5,
        le=600,
        description="wall-clock budget hint per external call. Env: EXTERNAL_FALLBACK_TIMEOUT_SECONDS.",
    )
    external_fallback_max_attempts: int = Field(
        default_factory=lambda: int(os.getenv("EXTERNAL_FALLBACK_MAX_ATTEMPTS", "1")),
        ge=1,
        le=5,
        description=(
            "max external attempts per asset for retryable provider errors. "
            "Env: EXTERNAL_FALLBACK_MAX_ATTEMPTS (default 1)."
        ),
    )
    external_fallback_circuit_breaker_threshold: int = Field(
        default_factory=lambda: int(os.getenv("EXTERNAL_FALLBACK_CIRCUIT_BREAKER_THRESHOLD", "5")),
        ge=1,
        le=100,
        description="failures before opening the circuit. Env: EXTERNAL_FALLBACK_CIRCUIT_BREAKER_THRESHOLD.",
    )
    external_fallback_circuit_breaker_cooldown_seconds: float = Field(
        default_factory=lambda: float(
            os.getenv("EXTERNAL_FALLBACK_CIRCUIT_BREAKER_COOLDOWN_SECONDS", "60")
        ),
        ge=1,
        le=3600,
        description="circuit open cooldown. Env: EXTERNAL_FALLBACK_CIRCUIT_BREAKER_COOLDOWN_SECONDS.",
    )
    external_fallback_max_image_dimension: int = Field(
        default_factory=lambda: int(os.getenv("EXTERNAL_FALLBACK_MAX_IMAGE_DIMENSION", "2048")),
        ge=256,
        le=8192,
        description="max longest image side before provider call. Env: EXTERNAL_FALLBACK_MAX_IMAGE_DIMENSION.",
    )
    multi_provider_fallback_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("MULTI_PROVIDER_FALLBACK_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "reserved: multi-provider chains are NOT implemented. Must stay false. "
            "Env: MULTI_PROVIDER_FALLBACK_ENABLED."
        ),
    )
    v3_capture_max_open_sessions_per_aisle: int = Field(
        default_factory=lambda: int(os.getenv("V3_CAPTURE_MAX_OPEN_SESSIONS_PER_AISLE", "1")),
        ge=1,
        le=20,
        description=(
            "v3 capture: max concurrent open (non-terminal, unclosed) sessions per aisle. "
            "Env: V3_CAPTURE_MAX_OPEN_SESSIONS_PER_AISLE (default 1)."
        ),
    )
    v3_capture_session_list_default_page_size: int = Field(
        default_factory=lambda: int(os.getenv("V3_CAPTURE_SESSION_LIST_DEFAULT_PAGE_SIZE", "25")),
        ge=1,
        le=500,
        description="Default page size for GET .../capture-sessions. Env: V3_CAPTURE_SESSION_LIST_DEFAULT_PAGE_SIZE.",
    )
    v3_capture_session_list_max_page_size: int = Field(
        default_factory=lambda: int(os.getenv("V3_CAPTURE_SESSION_LIST_MAX_PAGE_SIZE", "200")),
        ge=1,
        le=1000,
        description="Max page size for GET .../capture-sessions. Env: V3_CAPTURE_SESSION_LIST_MAX_PAGE_SIZE.",
    )
    v3_capture_staging_storage_prefix: str = Field(
        default_factory=lambda: (
            os.getenv("V3_CAPTURE_STAGING_STORAGE_PREFIX", "capture/staging") or "capture/staging"
        ).strip(),
        description=(
            "Relative prefix under artifact storage for capture staging blobs (not aisle SourceAsset paths). "
            "Env: V3_CAPTURE_STAGING_STORAGE_PREFIX."
        ),
    )
    v3_capture_grouping_max_gap_seconds: int = Field(
        default_factory=lambda: int(os.getenv("V3_CAPTURE_GROUPING_MAX_GAP_SECONDS", "60")),
        ge=1,
        le=86400,
        description=(
            "Max seconds between consecutive capture times within one temporal group (G3). "
            "Env: V3_CAPTURE_GROUPING_MAX_GAP_SECONDS."
        ),
    )
    v3_capture_clock_offset_min_seconds: int = Field(
        default_factory=lambda: int(os.getenv("V3_CAPTURE_CLOCK_OFFSET_MIN_SECONDS", "-86400")),
        ge=-864000,
        le=0,
        description="Min session clock offset seconds (Sprint 3). Env: V3_CAPTURE_CLOCK_OFFSET_MIN_SECONDS.",
    )
    v3_capture_clock_offset_max_seconds: int = Field(
        default_factory=lambda: int(os.getenv("V3_CAPTURE_CLOCK_OFFSET_MAX_SECONDS", "86400")),
        ge=0,
        le=864000,
        description="Max session clock offset seconds (Sprint 3). Env: V3_CAPTURE_CLOCK_OFFSET_MAX_SECONDS.",
    )
    v3_capture_preview_max_positions: int = Field(
        default_factory=lambda: int(os.getenv("V3_CAPTURE_PREVIEW_MAX_POSITIONS", "10000")),
        ge=1,
        le=50000,
        description="Max positions loaded for capture assignment preview per aisle. Env: V3_CAPTURE_PREVIEW_MAX_POSITIONS.",
    )
    v3_capture_time_confidence_exif: float = Field(
        default_factory=lambda: float(os.getenv("V3_CAPTURE_TIME_CONFIDENCE_EXIF", "0.85")),
        ge=0.0,
        le=1.0,
        description="Confidence when time is taken from EXIF (Sprint 3). Env: V3_CAPTURE_TIME_CONFIDENCE_EXIF.",
    )
    v3_capture_time_confidence_mtime: float = Field(
        default_factory=lambda: float(os.getenv("V3_CAPTURE_TIME_CONFIDENCE_MTIME", "0.55")),
        ge=0.0,
        le=1.0,
        description="Confidence when time is taken from file mtime (Sprint 3). Env: V3_CAPTURE_TIME_CONFIDENCE_MTIME.",
    )
    v3_capture_time_confidence_fallback: float = Field(
        default_factory=lambda: float(os.getenv("V3_CAPTURE_TIME_CONFIDENCE_FALLBACK", "0.35")),
        ge=0.0,
        le=1.0,
        description="Confidence when time falls back to ingest clock (Sprint 3). Env: V3_CAPTURE_TIME_CONFIDENCE_FALLBACK.",
    )
    ordered_capture_sessions_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("ORDERED_CAPTURE_SESSIONS_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "positioning: enable ordered capture session create/seal API. "
            "Default true; set ORDERED_CAPTURE_SESSIONS_ENABLED=false to disable rollout."
        ),
    )
    client_sequence_required: bool = Field(
        default_factory=lambda: (
            os.getenv("CLIENT_SEQUENCE_REQUIRED", "false").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "When true, uploads without client sequence_number are rejected for new clients "
            "(enforced on upload path, not ordered-capture API). Env: CLIENT_SEQUENCE_REQUIRED (default false)."
        ),
    )
    aisle_location_domain_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("AISLE_LOCATION_DOMAIN_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "positioning: enable aisle location CRUD API. "
            "Env: AISLE_LOCATION_DOMAIN_ENABLED (default true)."
        ),
    )
    aisle_location_labels_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("AISLE_LOCATION_LABELS_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "positioning: enable aisle location label issue/list/invalidate API. "
            "Env: AISLE_LOCATION_LABELS_ENABLED (default true)."
        ),
    )
    aisle_location_label_render_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("AISLE_LOCATION_LABEL_RENDER_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "positioning: enable label render/preview/download/batch API. "
            "Env: AISLE_LOCATION_LABEL_RENDER_ENABLED (default true)."
        ),
    )
    position_labels_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv(
                "POSITION_LABELS_ENABLED",
                os.getenv("AISLE_LOCATION_LABELS_ENABLED", "true"),
            )
            .strip()
            .lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Enable client-scoped positioning labels API. "
            "Env: POSITION_LABELS_ENABLED (falls back to AISLE_LOCATION_LABELS_ENABLED)."
        ),
    )
    position_label_render_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv(
                "POSITION_LABEL_RENDER_ENABLED",
                os.getenv("AISLE_LOCATION_LABEL_RENDER_ENABLED", "true"),
            )
            .strip()
            .lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Enable client-scoped positioning label render/preview/download. "
            "Env: POSITION_LABEL_RENDER_ENABLED "
            "(falls back to AISLE_LOCATION_LABEL_RENDER_ENABLED)."
        ),
    )
    positioning_label_hmac_secret: str = Field(
        default_factory=lambda: (os.getenv("POSITIONING_LABEL_HMAC_SECRET", "") or "").strip(),
        description=(
            "Backend-only HMAC-SHA256 secret for DINAMIC_POSITION signatures. "
            "Env: POSITIONING_LABEL_HMAC_SECRET (never ship to clients)."
        ),
    )
    positioning_label_hmac_key_version: int = Field(
        default_factory=lambda: int(os.getenv("POSITIONING_LABEL_HMAC_KEY_VERSION", "1") or "1"),
        ge=1,
        description="Active HMAC key version. Env: POSITIONING_LABEL_HMAC_KEY_VERSION.",
    )
    positioning_label_hmac_previous_secrets: str = Field(
        default_factory=lambda: (
            os.getenv("POSITIONING_LABEL_HMAC_PREVIOUS_SECRETS", "") or ""
        ).strip(),
        description=(
            "Optional rotation verify material as comma-separated version:secret. "
            "Env: POSITIONING_LABEL_HMAC_PREVIOUS_SECRETS."
        ),
    )
    positioning_label_signing_required: bool = Field(
        default_factory=lambda: (
            (
                os.getenv("POSITIONING_LABEL_SIGNING_REQUIRED", "").strip().lower()
                in ("1", "true", "yes")
            )
            if os.getenv("POSITIONING_LABEL_SIGNING_REQUIRED") is not None
            and os.getenv("POSITIONING_LABEL_SIGNING_REQUIRED", "").strip() != ""
            else (
                (os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "development").strip().lower()
                in ("production", "prod")
            )
        ),
        description=(
            "When true, label issue fails if POSITIONING_LABEL_HMAC_SECRET is missing. "
            "Defaults to true when APP_ENV=production; otherwise false unless explicitly set. "
            "Env: POSITIONING_LABEL_SIGNING_REQUIRED."
        ),
    )
    positioning_label_hmac_min_secret_length: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITIONING_LABEL_HMAC_MIN_SECRET_LENGTH", "16") or "16"
        ),
        ge=8,
        description=(
            "Minimum HMAC secret length when signing is required. "
            "Env: POSITIONING_LABEL_HMAC_MIN_SECRET_LENGTH (default 16)."
        ),
    )
    position_label_max_batch_size: int = Field(
        default_factory=lambda: int(os.getenv("POSITION_LABEL_MAX_BATCH_SIZE", "200") or "200"),
        ge=1,
        description="Max locations per sync batch render. Env: POSITION_LABEL_MAX_BATCH_SIZE.",
    )
    position_label_max_pdf_bytes: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_LABEL_MAX_PDF_BYTES", str(50 * 1024 * 1024))
            or str(50 * 1024 * 1024)
        ),
        ge=1024,
        description="Max batch PDF size in bytes. Env: POSITION_LABEL_MAX_PDF_BYTES.",
    )
    position_label_batch_sync_limit: int = Field(
        default_factory=lambda: int(os.getenv("POSITION_LABEL_BATCH_SYNC_LIMIT", "200") or "200"),
        ge=1,
        description=(
            "Alias/ cap for sync batch size (same role as POSITION_LABEL_MAX_BATCH_SIZE). "
            "Env: POSITION_LABEL_BATCH_SYNC_LIMIT."
        ),
    )
    position_label_detection_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_LABEL_DETECTION_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "detect DINAMIC_POSITION codes during CODE_SCAN. "
            "Env: POSITION_LABEL_DETECTION_ENABLED (default true)."
        ),
    )
    position_label_signature_validation_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_LABEL_SIGNATURE_VALIDATION_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "verify HMAC on DINAMIC_POSITION payloads. "
            "Env: POSITION_LABEL_SIGNATURE_VALIDATION_ENABLED (default true)."
        ),
    )
    position_preexistence_required: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_PREEXISTENCE_REQUIRED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Canonical position policy: require an existing scoped position label before "
            "operational acceptance. Defaults true for legacy compatibility. "
            "Env: POSITION_PREEXISTENCE_REQUIRED."
        ),
    )
    position_flexible_validation_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_FLEXIBLE_VALIDATION_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Master gate for accepting previously unknown positions. Flexible validation "
            "may run without auto-materialization. Env: POSITION_FLEXIBLE_VALIDATION_ENABLED."
        ),
    )
    position_signature_policy: str = Field(
        default_factory=lambda: (
            os.getenv("POSITION_SIGNATURE_POLICY", "REQUIRED").strip().upper() or "REQUIRED"
        ),
        description=(
            "Dinamic signature semantics: REQUIRED (legacy), OPTIONAL, or NOT_APPLICABLE. "
            "POSITIONING_ALLOW_UNSIGNED_LEGACY remains a separate catalog path when REQUIRED. "
            "Env: POSITION_SIGNATURE_POLICY (default REQUIRED)."
        ),
    )
    position_flexible_shadow_mode_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_FLEXIBLE_SHADOW_MODE_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Evaluate flexible policy in shadow without changing productive accept/reject. "
            "Env: POSITION_FLEXIBLE_SHADOW_MODE_ENABLED (default false)."
        ),
    )
    position_flexible_code_scan_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_FLEXIBLE_CODE_SCAN_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Channel gate: CODE_SCAN flexible accept. Requires master flexible validation. "
            "Env: POSITION_FLEXIBLE_CODE_SCAN_ENABLED (default false)."
        ),
    )
    position_flexible_vision_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_FLEXIBLE_VISION_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Channel gate: Vision flexible accept. Requires master flexible validation. "
            "Env: POSITION_FLEXIBLE_VISION_ENABLED (default false)."
        ),
    )
    position_flexible_mobile_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_FLEXIBLE_MOBILE_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Channel gate: mobile preliminary flexible accept. Requires master flexible. "
            "Env: POSITION_FLEXIBLE_MOBILE_ENABLED (default false)."
        ),
    )
    position_flexible_import_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_FLEXIBLE_IMPORT_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Channel gate: import flexible accept. Requires master flexible + "
            "POSITION_IMPORT_MATERIALIZATION_ENABLED. Env: POSITION_FLEXIBLE_IMPORT_ENABLED."
        ),
    )
    position_flexible_review_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_FLEXIBLE_REVIEW_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Channel gate: review UpdatePositionCode flexible validate/materialize. "
            "Requires master flexible. Env: POSITION_FLEXIBLE_REVIEW_ENABLED (default false)."
        ),
    )
    position_auto_materialization_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_AUTO_MATERIALIZATION_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Materialize canonically valid V2 mobile position references. Enabling requires "
            "flexible validation and disables preexistence enforcement. "
            "Env: POSITION_AUTO_MATERIALIZATION_ENABLED."
        ),
    )
    position_import_materialization_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_IMPORT_MATERIALIZATION_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Materialize TXT/CSV/ZIP import position codes via the canonical "
            "materializer. Requires POSITION_AUTO_MATERIALIZATION_ENABLED. Default false. "
            "Env: POSITION_IMPORT_MATERIALIZATION_ENABLED."
        ),
    )
    position_materialization_recovery_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_MATERIALIZATION_RECOVERY_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "Explicitly enable durable association recovery when auto-materialization is off. "
            "Recovery is also eligible when POSITION_AUTO_MATERIALIZATION_ENABLED=true."
        ),
    )
    position_materialization_recovery_interval_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_MATERIALIZATION_RECOVERY_INTERVAL_SEC", "60") or "60"
        ),
        ge=1,
        le=3600,
    )
    position_materialization_recovery_batch_size: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_MATERIALIZATION_RECOVERY_BATCH_SIZE", "20") or "20"
        ),
        ge=1,
        le=1000,
    )
    position_materialization_recovery_max_attempts: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_MATERIALIZATION_RECOVERY_MAX_ATTEMPTS", "5") or "5"
        ),
        ge=1,
        le=100,
    )
    position_materialization_recovery_lease_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_MATERIALIZATION_RECOVERY_LEASE_SEC", "120") or "120"
        ),
        ge=5,
        le=3600,
    )
    position_materialization_recovery_backoff_base_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_MATERIALIZATION_RECOVERY_BACKOFF_BASE_SEC", "60") or "60"
        ),
        ge=1,
        le=86400,
    )
    position_materialization_recovery_backoff_max_sec: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_MATERIALIZATION_RECOVERY_BACKOFF_MAX_SEC", "3600") or "3600"
        ),
        ge=1,
        le=604800,
    )

    @property
    def position_materialization_recovery_active(self) -> bool:
        return (
            self.position_auto_materialization_enabled
            or self.position_materialization_recovery_enabled
        )

    positioning_allow_unsigned_legacy: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITIONING_ALLOW_UNSIGNED_LEGACY", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, catalog-registered v1 UNSIGNED position labels without QR signature "
            "may resolve as LEGACY_UNSIGNED_REQUIRES_REVIEW (requires_review). "
            "When false, missing signature is always REJECT (MISSING_SIGNATURE). "
            "Env: POSITIONING_ALLOW_UNSIGNED_LEGACY (default true for backward compatibility)."
        ),
    )
    position_label_detection_persistence_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_LABEL_DETECTION_PERSISTENCE_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "persist image_position_label_detections rows. "
            "Env: POSITION_LABEL_DETECTION_PERSISTENCE_ENABLED (default true)."
        ),
    )
    position_reconciliation_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_RECONCILIATION_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description="position reconciliation feature gate (default true).",
    )
    position_reconciliation_persistence_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_RECONCILIATION_PERSISTENCE_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description="Persist position reconciliation revisions (default true).",
    )
    position_reconciliation_auto_run_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_RECONCILIATION_AUTO_RUN_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description="Run best-effort after successful job finalization.",
    )
    position_reconciliation_required: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_RECONCILIATION_REQUIRED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description="Fail job finalization when position reconciliation fails (default false).",
    )
    position_manual_overrides_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_MANUAL_OVERRIDES_ENABLED", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "manual position override write gate (default false). "
            "Existing overrides remain effective and readable when disabled."
        ),
    )
    position_operational_ux_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_OPERATIONAL_UX_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "aisle positioning operational view + sequence APIs. "
            "Env: POSITION_OPERATIONAL_UX_ENABLED (default true)."
        ),
    )
    position_reprocessing_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_REPROCESSING_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "aisle-level positioning reprocess action. "
            "Env: POSITION_REPROCESSING_ENABLED (default true)."
        ),
    )
    position_processing_recovery_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_PROCESSING_RECOVERY_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "expose recover as an allowed positioning action when "
            "processing-state is recoverable. Env: POSITION_PROCESSING_RECOVERY_ENABLED "
            "(default true)."
        ),
    )
    position_results_enrichment_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_RESULTS_ENRICHMENT_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "expose published reconciliation assignments on result reads. "
            "Env: POSITION_RESULTS_ENRICHMENT_ENABLED (default true)."
        ),
    )
    position_results_export_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_RESULTS_EXPORT_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "include position assignment columns in CSV/XLSX exports. "
            "Env: POSITION_RESULTS_EXPORT_ENABLED (default true)."
        ),
    )
    position_results_filters_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_RESULTS_FILTERS_ENABLED", "true").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "honor with_position / position_* query filters on result lists. "
            "Env: POSITION_RESULTS_FILTERS_ENABLED (default true)."
        ),
    )
    position_label_max_payload_bytes: int = Field(
        default_factory=lambda: int(
            os.getenv("POSITION_LABEL_MAX_PAYLOAD_BYTES", "4096") or "4096"
        ),
        ge=256,
        description="Max DINAMIC_POSITION payload size. Env: POSITION_LABEL_MAX_PAYLOAD_BYTES.",
    )
    position_label_max_codes_per_image: int = Field(
        default_factory=lambda: int(os.getenv("POSITION_LABEL_MAX_CODES_PER_IMAGE", "32") or "32"),
        ge=1,
        description=(
            "Max POSITION candidates validated/persisted per image "
            "(does not drop item CODE_SCAN candidates). "
            "Env: POSITION_LABEL_MAX_CODES_PER_IMAGE."
        ),
    )
    position_label_persist_no_label: bool = Field(
        default_factory=lambda: (
            os.getenv("POSITION_LABEL_PERSIST_NO_LABEL", "false").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, persist a NO_LABEL row for images without position QR. "
            "Default false (absence of rows means no detection). "
            "Env: POSITION_LABEL_PERSIST_NO_LABEL."
        ),
    )
    legacy_image_order_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("LEGACY_IMAGE_ORDER_ENABLED", "true").strip().lower() in ("1", "true", "yes")
        ),
        description=(
            "Allow legacy image-order derivation when client sequence is absent "
            "(upload/process path). Env: LEGACY_IMAGE_ORDER_ENABLED (default true)."
        ),
    )

    @model_validator(mode="after")
    def validate_upload_size_relationship(self) -> Self:
        """Per-request total must be able to fit at least one max-size file."""
        if (
            not self.position_flexible_validation_enabled
            and not self.position_preexistence_required
        ):
            raise ValueError(
                "POSITION_PREEXISTENCE_REQUIRED=false requires "
                "POSITION_FLEXIBLE_VALIDATION_ENABLED=true"
            )
        if self.position_auto_materialization_enabled and (
            not self.position_flexible_validation_enabled or self.position_preexistence_required
        ):
            raise ValueError(
                "POSITION_AUTO_MATERIALIZATION_ENABLED=true requires "
                "POSITION_FLEXIBLE_VALIDATION_ENABLED=true and "
                "POSITION_PREEXISTENCE_REQUIRED=false"
            )
        if self.position_import_materialization_enabled and (
            not self.position_auto_materialization_enabled
        ):
            raise ValueError(
                "POSITION_IMPORT_MATERIALIZATION_ENABLED=true requires "
                "POSITION_AUTO_MATERIALIZATION_ENABLED=true"
            )
        signature_policy = str(self.position_signature_policy or "").strip().upper()
        if signature_policy not in {"REQUIRED", "OPTIONAL", "NOT_APPLICABLE"}:
            raise ValueError(
                "POSITION_SIGNATURE_POLICY must be REQUIRED, OPTIONAL, or NOT_APPLICABLE"
            )
        object.__setattr__(self, "position_signature_policy", signature_policy)

        channel_flags = {
            "POSITION_FLEXIBLE_CODE_SCAN_ENABLED": self.position_flexible_code_scan_enabled,
            "POSITION_FLEXIBLE_VISION_ENABLED": self.position_flexible_vision_enabled,
            "POSITION_FLEXIBLE_MOBILE_ENABLED": self.position_flexible_mobile_enabled,
            "POSITION_FLEXIBLE_IMPORT_ENABLED": self.position_flexible_import_enabled,
            "POSITION_FLEXIBLE_REVIEW_ENABLED": self.position_flexible_review_enabled,
        }
        if any(channel_flags.values()) and not self.position_flexible_validation_enabled:
            enabled = ", ".join(name for name, on in channel_flags.items() if on)
            raise ValueError(
                f"{enabled} requires POSITION_FLEXIBLE_VALIDATION_ENABLED=true"
            )
        if self.position_flexible_import_enabled and (
            not self.position_import_materialization_enabled
        ):
            raise ValueError(
                "POSITION_FLEXIBLE_IMPORT_ENABLED=true requires "
                "POSITION_IMPORT_MATERIALIZATION_ENABLED=true "
                "(and therefore POSITION_AUTO_MATERIALIZATION_ENABLED=true)"
            )
        if (
            self.position_materialization_recovery_backoff_max_sec
            < self.position_materialization_recovery_backoff_base_sec
        ):
            raise ValueError(
                "POSITION_MATERIALIZATION_RECOVERY_BACKOFF_MAX_SEC must be >= "
                "POSITION_MATERIALIZATION_RECOVERY_BACKOFF_BASE_SEC"
            )
        if self.max_upload_file_size_mb <= 0 or self.max_upload_request_size_mb <= 0:
            raise ValueError(
                "max_upload_file_size_mb and max_upload_request_size_mb must both be > 0"
            )
        if self.max_upload_request_size_mb < self.max_upload_file_size_mb:
            raise ValueError(
                "max_upload_request_size_mb must be >= max_upload_file_size_mb "
                f"(got max_upload_request_size_mb={self.max_upload_request_size_mb}MB, "
                f"max_upload_file_size_mb={self.max_upload_file_size_mb}MB)"
            )
        return self


class PhotosInputSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # Stage 2.2.A — Photos input (create job with N photos instead of video)
    enable_photos_input: bool = Field(
        default_factory=lambda: (
            os.getenv("ENABLE_PHOTOS_INPUT", "true").strip().lower() in ("1", "true", "yes")
        ),
        description="If False, POST with input_type=photos returns 422. Env: ENABLE_PHOTOS_INPUT (default true).",
    )
    max_photos_per_job: int = Field(
        default_factory=lambda: int(os.getenv("MAX_PHOTOS_PER_JOB", "12")),
        ge=1,
        le=100,
        description="Max number of photos per create-job when input_type=photos. Env: MAX_PHOTOS_PER_JOB.",
    )
    photos_max_total_bytes: int = Field(
        default_factory=lambda: int(os.getenv("PHOTOS_MAX_TOTAL_BYTES", str(25 * 1024 * 1024))),
        ge=1024,
        le=200 * 1024 * 1024,
        description="Max total decoded bytes for all photos in one job (default 25 MB). Env: PHOTOS_MAX_TOTAL_BYTES.",
    )
    # Stage 2.2.C — Photo normalization (resize + JPEG re-encode before LLM/evidence)
    photo_resize_max_side: int = Field(
        default_factory=lambda: int(os.getenv("PHOTO_RESIZE_MAX_SIDE", "1280")),
        ge=320,
        le=4096,
        description="Max side (px) for photo normalization resize. Env: PHOTO_RESIZE_MAX_SIDE.",
    )
    photo_jpeg_quality: int = Field(
        default_factory=lambda: int(os.getenv("PHOTO_JPEG_QUALITY", "85")),
        ge=1,
        le=100,
        description="JPEG quality (1-100) for normalized photos. Env: PHOTO_JPEG_QUALITY.",
    )
    photos_keep_originals: bool = Field(
        default_factory=lambda: (
            os.getenv("PHOTOS_KEEP_ORIGINALS", "false").strip().lower() in ("1", "true", "yes")
        ),
        description="If true, keep originals in input_photos (normalized still written). Env: PHOTOS_KEEP_ORIGINALS.",
    )
    photos_min_side: int = Field(
        default_factory=lambda: int(os.getenv("PHOTOS_MIN_SIDE", "320")),
        ge=64,
        le=2048,
        description="Min side (px) for photos; smaller images fail. Env: PHOTOS_MIN_SIDE.",
    )
    photos_max_single_bytes: int | None = Field(
        default_factory=lambda: parse_photos_max_single_bytes(),
        description="Max bytes per single original photo (optional). Env: PHOTOS_MAX_SINGLE_BYTES. Unset = no limit.",
    )


class DatabasePersistenceSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # Stage 8 — SQL Server persistence (optional). Credentials only from env.
    sqlserver_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SQLSERVER_ENABLED", "true").strip().lower() in ("1", "true", "yes")
        ),
        description="Use SQL Server as source of truth for jobs, pallet_results, job_events. Default True; set to false to use only filesystem.",
    )
    sqlserver_connection_string: str = Field(
        default_factory=default_sqlserver_connection_string,
        description=(
            "Effective ODBC connection string: SQLSERVER_CONNECTION_STRING if set, else built from "
            "SQLSERVER_SERVER, SQLSERVER_DATABASE, SQLSERVER_UID, SQLSERVER_PWD, and SQLSERVER_DRIVER "
            "(or auto-detected ODBC driver)."
        ),
    )
    engine_version: str = Field(
        default_factory=lambda: os.getenv("ENGINE_VERSION", "v2.0"),
        description="Engine version identifier for job records.",
    )
    # Legacy Stage-8 SQL (`jobs` / `pallet_results` / `job_events`) soft freeze (optional).
    legacy_stage8_sql_writes_disabled: bool = Field(
        default_factory=lambda: (
            os.getenv("LEGACY_STAGE8_SQL_WRITES_DISABLED", "").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, block INSERT/UPDATE-style operations in ``src.database.repository`` for legacy "
            "Stage-8 tables; reads still run. Default false (unset) preserves historical behavior. "
            "Env: LEGACY_STAGE8_SQL_WRITES_DISABLED."
        ),
    )
    legacy_stage8_sql_bridge_disabled: bool = Field(
        default_factory=lambda: (
            os.getenv("LEGACY_STAGE8_SQL_BRIDGE_DISABLED", "").strip().lower()
            in ("1", "true", "yes")
        ),
        description=(
            "When true, legacy Stage-8 SQL bridge mode is DISABLED "
            "(``job_store._db_repos()`` is never consulted on the claim path). "
            "When false (default), mode is DRAIN_REQUIRED: the ``jobs`` table must be "
            "available; bridge failures yield CLAIM_UNAVAILABLE (not idle-healthy). "
            "Env: LEGACY_STAGE8_SQL_BRIDGE_DISABLED. Prefer setting true in v3-only "
            "deployments; removal of the bridge is planned once no legacy producers remain "
            "(retire after dedicated cutover ticket, not an indefinite alias)."
        ),
    )


class DebugRuntimeSettings(BaseModel):
    model_config = {"extra": "forbid"}

    debug_save_frames: bool = Field(
        default_factory=lambda: (
            os.getenv("DEBUG_SAVE_FRAMES", "false").lower() in ("true", "1", "yes")
        ),
        description="Si es True, guarda los frames procesados para debug.",
    )
    debug_log_full_analysis_prompt: bool = Field(
        default_factory=lambda: (
            os.getenv("DEBUG_LOG_FULL_ANALYSIS_PROMPT", "false").lower() in ("true", "1", "yes")
        ),
        description=(
            "when True, execution_log includes full analysis prompt_text on "
            "'Analysis request prepared'. Default False (hash + length only)."
        ),
    )
    execution_log_include_full_prompt: bool = Field(
        default_factory=lambda: (
            os.getenv("EXECUTION_LOG_INCLUDE_FULL_PROMPT", "false").lower() in ("true", "1", "yes")
        ),
        description=(
            "When True, execution_log 'Analysis request prepared' includes full prompt_text plus "
            "SHA-256 and length (operator audit; may contain supplier-editable instructions). "
            "Default False. Env: EXECUTION_LOG_INCLUDE_FULL_PROMPT. Independent of "
            "DEBUG_LOG_FULL_ANALYSIS_PROMPT."
        ),
    )


class AuthSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # Auth (v3.2.1 — minimal administrative authentication)
    admin_username: str = Field(
        default_factory=lambda: (os.getenv("ADMIN_USERNAME", "") or "").strip(),
        description="Single administrator username for v3.2.1 auth. Env: ADMIN_USERNAME.",
    )
    admin_password_hash: str = Field(
        default_factory=lambda: (os.getenv("ADMIN_PASSWORD_HASH", "") or "").strip(),
        description="Password hash for administrator (no plaintext). Env: ADMIN_PASSWORD_HASH.",
    )
    auth_jairo_password_hash: str = Field(
        default_factory=lambda: (os.getenv("AUTH_JAIRO_PASSWORD_HASH", "") or "").strip(),
        description=(
            "Temporary optional second operator (NOT multi-user product support): fixed login "
            "username 'Jairo', case-sensitive, passlib/bcrypt hash only (empty/absent = disabled). "
            "Requires ADMIN_USERNAME and ADMIN_PASSWORD_HASH to both be set — Jairo cannot replace "
            "the primary admin. Env: AUTH_JAIRO_PASSWORD_HASH."
        ),
    )
    auth_admin_client_id: str = Field(
        default_factory=lambda: (os.getenv("AUTH_ADMIN_CLIENT_ID", "") or "").strip(),
        description=(
            "Optional client/company scope for the primary admin JWT. When set, Observability "
            "reads are restricted to inventories with that client_id. Empty = platform-unbound. "
            "Env: AUTH_ADMIN_CLIENT_ID."
        ),
    )
    auth_jairo_client_id: str = Field(
        default_factory=lambda: (os.getenv("AUTH_JAIRO_CLIENT_ID", "") or "").strip(),
        description=(
            "Optional client/company scope for the Jairo operator JWT. Env: AUTH_JAIRO_CLIENT_ID."
        ),
    )
    auth_labels_portal_username: str = Field(
        default_factory=lambda: (os.getenv("AUTH_LABELS_PORTAL_USERNAME", "") or "").strip(),
        description=(
            "Optional dedicated label-portal login username (role label_operator). "
            "Requires hash + client_id. Env: AUTH_LABELS_PORTAL_USERNAME."
        ),
    )
    auth_labels_portal_password_hash: str = Field(
        default_factory=lambda: (os.getenv("AUTH_LABELS_PORTAL_PASSWORD_HASH", "") or "").strip(),
        description=(
            "Bcrypt hash for optional label-portal-only principal. Env: AUTH_LABELS_PORTAL_PASSWORD_HASH."
        ),
    )
    auth_labels_portal_client_id: str = Field(
        default_factory=lambda: (os.getenv("AUTH_LABELS_PORTAL_CLIENT_ID", "") or "").strip(),
        description=(
            "Required client scope when label-portal principal is enabled. "
            "Env: AUTH_LABELS_PORTAL_CLIENT_ID."
        ),
    )
    auth_token_secret: str = Field(
        default_factory=lambda: (os.getenv("AUTH_TOKEN_SECRET", "") or "").strip(),
        description="Secret key used to sign auth tokens. Env: AUTH_TOKEN_SECRET.",
    )
    auth_token_expires_minutes: int = Field(
        default_factory=lambda: int(os.getenv("AUTH_TOKEN_EXPIRES_MINUTES", "15")),
        ge=1,
        le=7 * 24 * 60,
        description="Access token lifetime in minutes for admin access (default 15). Env: AUTH_TOKEN_EXPIRES_MINUTES.",
    )
    auth_refresh_token_expires_minutes: int = Field(
        default_factory=lambda: int(
            os.getenv("AUTH_REFRESH_TOKEN_EXPIRES_MINUTES", str(30 * 24 * 60))
        ),
        ge=1,
        le=60 * 24 * 365,
        description="Refresh token lifetime in minutes for admin sessions (default 30 days). Env: AUTH_REFRESH_TOKEN_EXPIRES_MINUTES.",
    )


class EvidenceSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # Stage 2.1.D — Evidence pack
    evidence_k_overview: int = Field(
        default_factory=lambda: int(os.getenv("EVIDENCE_K_OVERVIEW", "3")),
        ge=1,
        le=20,
        description="Mejores frames de overview por entidad. Env: EVIDENCE_K_OVERVIEW.",
    )
    evidence_k_pos_candidates: int = Field(
        default_factory=lambda: int(os.getenv("EVIDENCE_K_POS_CANDIDATES", "5")),
        ge=1,
        le=20,
        description="Candidatos de crop de etiqueta de posición. Env: EVIDENCE_K_POS_CANDIDATES.",
    )
    evidence_k_prod_candidates: int = Field(
        default_factory=lambda: int(os.getenv("EVIDENCE_K_PROD_CANDIDATES", "5")),
        ge=1,
        le=20,
        description="Candidatos de crop de etiqueta de producto. Env: EVIDENCE_K_PROD_CANDIDATES.",
    )
    evidence_max_images_per_pallet: int = Field(
        default_factory=lambda: int(os.getenv("EVIDENCE_MAX_IMAGES_PER_PALLET", "25")),
        ge=1,
        le=100,
        description="Límite total de imágenes por entidad. Env: EVIDENCE_MAX_IMAGES_PER_PALLET.",
    )
    evidence_jpeg_quality: int = Field(
        default_factory=lambda: int(os.getenv("EVIDENCE_JPEG_QUALITY", "85")),
        ge=1,
        le=100,
        description="Calidad JPEG para evidencia. Env: EVIDENCE_JPEG_QUALITY.",
    )


class ObservabilitySettings(BaseModel):
    model_config = {"extra": "forbid"}

    observability_execution_log_retention_days: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_EXECUTION_LOG_RETENTION_DAYS", "90")),
        ge=1,
        le=3650,
        description="Retention days for execution log objects. Env: OBSERVABILITY_EXECUTION_LOG_RETENTION_DAYS.",
    )
    observability_input_artifact_retention_days: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_INPUT_ARTIFACT_RETENTION_DAYS", "90")),
        ge=1,
        le=3650,
        description="Retention days for INPUT artifacts. Env: OBSERVABILITY_INPUT_ARTIFACT_RETENTION_DAYS.",
    )
    observability_intermediate_artifact_retention_days: int = Field(
        default_factory=lambda: int(
            os.getenv("OBSERVABILITY_INTERMEDIATE_ARTIFACT_RETENTION_DAYS", "30")
        ),
        ge=1,
        le=3650,
        description="Retention days for INTERMEDIATE artifacts. Env: OBSERVABILITY_INTERMEDIATE_ARTIFACT_RETENTION_DAYS.",
    )
    observability_output_artifact_retention_days: int = Field(
        default_factory=lambda: int(
            os.getenv("OBSERVABILITY_OUTPUT_ARTIFACT_RETENTION_DAYS", "180")
        ),
        ge=1,
        le=3650,
        description="Retention days for OUTPUT artifacts. Env: OBSERVABILITY_OUTPUT_ARTIFACT_RETENTION_DAYS.",
    )
    observability_debug_artifact_retention_days: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_DEBUG_ARTIFACT_RETENTION_DAYS", "14")),
        ge=1,
        le=3650,
        description="Retention days for DEBUG artifacts. Env: OBSERVABILITY_DEBUG_ARTIFACT_RETENTION_DAYS.",
    )
    observability_signed_url_ttl_seconds: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_SIGNED_URL_TTL_SECONDS", "300")),
        ge=30,
        le=3600,
        description=(
            "Reserved TTL for Observability signed URLs. Artifact downloads are proxied "
            "through the API (no browser redirect to GCS/S3) to avoid CORS on fetch. "
            "Env: OBSERVABILITY_SIGNED_URL_TTL_SECONDS."
        ),
    )
    observability_text_preview_max_bytes: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_TEXT_PREVIEW_MAX_BYTES", "65536")),
        ge=1024,
        le=5_000_000,
        description="Max bytes for text artifact preview. Env: OBSERVABILITY_TEXT_PREVIEW_MAX_BYTES.",
    )
    observability_json_preview_max_bytes: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_JSON_PREVIEW_MAX_BYTES", "131072")),
        ge=1024,
        le=5_000_000,
        description="Max bytes for JSON artifact preview. Env: OBSERVABILITY_JSON_PREVIEW_MAX_BYTES.",
    )
    observability_image_preview_max_bytes: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_IMAGE_PREVIEW_MAX_BYTES", "2097152")),
        ge=1024,
        le=20_000_000,
        description="Max bytes for image artifact preview. Env: OBSERVABILITY_IMAGE_PREVIEW_MAX_BYTES.",
    )
    observability_log_page_size: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_LOG_PAGE_SIZE", "100")),
        ge=1,
        le=500,
        description="Default execution-log page size. Env: OBSERVABILITY_LOG_PAGE_SIZE.",
    )
    observability_log_max_page_size: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_LOG_MAX_PAGE_SIZE", "500")),
        ge=1,
        le=1000,
        description="Max execution-log page size. Env: OBSERVABILITY_LOG_MAX_PAGE_SIZE.",
    )
    observability_log_max_scan_bytes: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_LOG_MAX_SCAN_BYTES", "8000000")),
        ge=64_000,
        le=200_000_000,
        description="Max bytes scanned per incremental log page request. Env: OBSERVABILITY_LOG_MAX_SCAN_BYTES.",
    )
    observability_download_max_bytes: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_DOWNLOAD_MAX_BYTES", "104857600")),
        ge=0,
        le=5_000_000_000,
        description=(
            "Max artifact download size in bytes. 0 = unlimited (must be set explicitly). "
            "Default 104857600 (100MB). Env: OBSERVABILITY_DOWNLOAD_MAX_BYTES."
        ),
    )
    observability_input_snapshot_required: bool = Field(
        default_factory=lambda: (
            os.getenv("OBSERVABILITY_INPUT_SNAPSHOT_REQUIRED", "true").strip().lower()
            in ("1", "true", "yes", "on")
        ),
        description=(
            "When true, a failure to persist the job input snapshot (job_source_assets) fails "
            "the job with INPUT_SNAPSHOT_PERSIST_FAILED. When false, the failure is recorded as a "
            "warning on the job result and the run continues. Env: OBSERVABILITY_INPUT_SNAPSHOT_REQUIRED."
        ),
    )
    observability_download_max_concurrent: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_DOWNLOAD_MAX_CONCURRENT", "4")),
        ge=1,
        le=64,
        description=(
            "Max concurrent artifact/source-asset downloads for Observability batch operations. "
            "Env: OBSERVABILITY_DOWNLOAD_MAX_CONCURRENT."
        ),
    )
    observability_download_temp_dir: str | None = Field(
        default_factory=lambda: os.getenv("OBSERVABILITY_DOWNLOAD_TEMP_DIR") or None,
        description=(
            "Optional directory for staging Observability artifact downloads. Defaults to the "
            "system temp directory when unset. Env: OBSERVABILITY_DOWNLOAD_TEMP_DIR."
        ),
    )
    observability_download_temp_max_total_bytes: int = Field(
        default_factory=lambda: int(os.getenv("OBSERVABILITY_DOWNLOAD_TEMP_MAX_TOTAL_BYTES", "0")),
        ge=0,
        le=50_000_000_000,
        description=(
            "Max aggregate bytes staged concurrently in the download temp dir. 0 = unlimited. "
            "Env: OBSERVABILITY_DOWNLOAD_TEMP_MAX_TOTAL_BYTES."
        ),
    )


class ConsolidationSettings(BaseModel):
    model_config = {"extra": "forbid"}

    # Consolidation (Bloque 3)
    consolidation_mad_threshold: float = Field(
        default_factory=lambda: float(os.getenv("CONSOLIDATION_MAD_THRESHOLD", "3.0")),
        ge=0.5,
        le=10.0,
        description="Factor k para filtrado de outliers por MAD (0.5 a 10.0).",
    )
    consolidation_min_evidence_frames: int = Field(
        default_factory=lambda: int(os.getenv("CONSOLIDATION_MIN_EVIDENCE_FRAMES", "2")),
        ge=1,
        le=20,
        description="Mínimo de observaciones (inliers) para no descartar producto (1 a 20).",
    )
    consolidation_min_confidence: float = Field(
        default_factory=lambda: float(os.getenv("CONSOLIDATION_MIN_CONFIDENCE", "0.45")),
        ge=0.0,
        le=1.0,
        description="Mínima confianza final para no descartar producto fantasma (0 a 1).",
    )


class LiveStreamSettings(BaseModel):
    model_config = {"extra": "forbid"}

    live_stream_enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("LIVE_STREAM_ENABLED", "false").strip().lower() in ("1", "true", "yes")
        ),
        description="Enable DIN-508 live stream API and MediaMTX auth callback. Env: LIVE_STREAM_ENABLED.",
    )
    live_stream_rtmp_publish_base_url: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_RTMP_PUBLISH_BASE_URL", "") or "").strip(),
        description="RTMP publish URL prefix (e.g. rtmp://host:1935). Env: LIVE_STREAM_RTMP_PUBLISH_BASE_URL.",
    )
    live_stream_hls_base_url: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_HLS_BASE_URL", "") or "").strip(),
        description="HLS origin base (browser may use same-origin proxy in production). Env: LIVE_STREAM_HLS_BASE_URL.",
    )
    live_stream_mediamtx_api_url: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_MEDIAMTX_API_URL", "") or "").strip(),
        description="Optional MediaMTX API for path status (localhost only). Env: LIVE_STREAM_MEDIAMTX_API_URL.",
    )
    live_stream_mediamtx_hls_url: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_MEDIAMTX_HLS_URL", "") or "").strip(),
        description=(
            "Internal MediaMTX HLS origin for API-side proxy (e.g. http://dinamic-mediamtx-poc:8888). "
            "When set, browser clients use same-origin HLS via /live-stream/hls. "
            "Env: LIVE_STREAM_MEDIAMTX_HLS_URL."
        ),
    )
    mediamtx_http_auth_secret: str = Field(
        default_factory=lambda: (os.getenv("MEDIAMTX_HTTP_AUTH_SECRET", "") or "").strip(),
        description="Shared secret header for MediaMTX → FastAPI auth callback. Env: MEDIAMTX_HTTP_AUTH_SECRET.",
    )
    live_stream_public_link_base_url: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_PUBLIC_LINK_BASE_URL", "") or "").strip(),
        description="Public site origin for /live/<token> links. Env: LIVE_STREAM_PUBLIC_LINK_BASE_URL.",
    )
    live_stream_public_grant_default_ttl_hours: int = Field(
        default_factory=lambda: int(os.getenv("LIVE_STREAM_PUBLIC_GRANT_DEFAULT_TTL_HOURS", "24")),
        ge=1,
        le=24 * 30,
        description="Default public link TTL hours. Env: LIVE_STREAM_PUBLIC_GRANT_DEFAULT_TTL_HOURS.",
    )
    live_stream_fixed_publish_username: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_FIXED_PUBLISH_USERNAME", "") or "").strip(),
        description="Optional fixed RTMP publish user (local DJI). Env: LIVE_STREAM_FIXED_PUBLISH_USERNAME.",
    )
    live_stream_fixed_publish_password: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_FIXED_PUBLISH_PASSWORD", "") or "").strip(),
        description="Optional fixed RTMP publish password. Env: LIVE_STREAM_FIXED_PUBLISH_PASSWORD.",
    )
    live_stream_fixed_read_username: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_FIXED_READ_USERNAME", "") or "").strip(),
        description="Optional fixed HLS read user (defaults to publish user + _view). Env: LIVE_STREAM_FIXED_READ_USERNAME.",
    )
    live_stream_fixed_read_password: str = Field(
        default_factory=lambda: (os.getenv("LIVE_STREAM_FIXED_READ_PASSWORD", "") or "").strip(),
        description="Optional fixed HLS read password (defaults to publish password). Env: LIVE_STREAM_FIXED_READ_PASSWORD.",
    )
