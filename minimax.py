"""CLI entry point and shared backend primitives for the H3 pipeline.

Planning and direction belong to their stage modules; this module owns only
configuration, input parsing, raw LLM transport, and ComfyUI/media primitives.
Archived implementations are not part of the runtime.
"""
import argparse
import builtins
import io
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import copy
import requests
from types import MappingProxyType
from PIL import Image, UnidentifiedImageError
from narrative_planning import PlanningError

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json"), encoding="utf-8") as _settings_file:
    SETTINGS = json.load(_settings_file)

ACTIVE_PIPELINE_RUNTIME = None

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

CONSOLE_LOG_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["CONSOLE_LOG_FILE"])

CONSOLE_LOG_LOCK = threading.Lock()

def console_log(*values, sep=" ", end="\n", file=None, flush=False):
    """Append a print-formatted message to disk and its original console stream."""
    buffer = io.StringIO()
    builtins.print(*values, sep=sep, end=end, file=buffer)
    message = buffer.getvalue()
    stream = sys.stdout if file is None else file
    if getattr(stream, "_run_console_tee", False):
        builtins.print(message, end="", file=stream, flush=flush)
        return
    with CONSOLE_LOG_LOCK:
        os.makedirs(os.path.dirname(os.path.abspath(CONSOLE_LOG_FILE)), exist_ok=True)
        with open(CONSOLE_LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(message)
        builtins.print(message, end="", file=file, flush=flush)

LLM_HOST_URL = (
    os.environ.get("MINIMAX_LLM_HOST_URL")
    or os.environ.get("MINIMAX_LM_STUDIO_URL")
    or SETTINGS["llm"]["defaults"]["host_url"]
).rstrip("/")

COMFY_URL = os.environ.get(
    "MINIMAX_COMFY_URL",
    SETTINGS["comfyui"]["url"]
).rstrip("/")

if os.name == "nt":
    DEFAULT_COMFY_OUTPUT = SETTINGS["paths"]["comfy_output_windows"]
    DEFAULT_COMFY_INPUT = SETTINGS["paths"]["comfy_input_windows"]
else:
    DEFAULT_COMFY_OUTPUT = os.path.expanduser(SETTINGS["paths"]["comfy_output_posix"])
    DEFAULT_COMFY_INPUT = os.path.expanduser(SETTINGS["paths"]["comfy_input_posix"])

COMFY_OUTPUT = os.path.abspath(
    os.path.expandvars(
        os.path.expanduser(
            os.environ.get("MINIMAX_COMFYUI_OUTPUT", DEFAULT_COMFY_OUTPUT)
        )
    )
)

COMFY_INPUT = os.path.abspath(
    os.path.expandvars(
        os.path.expanduser(
            os.environ.get("MINIMAX_COMFYUI_INPUT", DEFAULT_COMFY_INPUT)
        )
    )
)

LORA_DIRECTORY = SETTINGS["paths"]["LORA_DIRECTORY"]

INITIAL_WORKFLOW_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["INITIAL_WORKFLOW_FILE"])

APPEND_WORKFLOW_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["APPEND_WORKFLOW_FILE"])

STORY_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["STORY_FILE"])

BEATS_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["BEATS_FILE"])

PHRASE_EXCLUSIONS_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["PHRASE_EXCLUSIONS_FILE"])

SUBJECT_DEFINITIONS_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["SUBJECT_DEFINITIONS_FILE"])

CANONICAL_DATA_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["CANONICAL_DATA_FILE"])

CHARACTER_CANON_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["CHARACTER_CANON_FILE"])

ENVIRONMENT_CANON_FILE = os.path.join(os.path.dirname(CHARACTER_CANON_FILE), "environment_canon.json")

PROMPT_HISTORY_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["PROMPT_HISTORY_FILE"])

EXPANDED_STORY_FILE = os.path.join(SCRIPT_DIR, SETTINGS["paths"]["EXPANDED_STORY_FILE"])

DEFAULT_GENERATED_PROMPT_SEGMENT_LENGTH = SETTINGS["runtime"]["DEFAULT_GENERATED_PROMPT_SEGMENT_LENGTH"]

DEFAULT_GENERATED_PROMPT_MEGAPIXELS = SETTINGS["runtime"]["DEFAULT_GENERATED_PROMPT_MEGAPIXELS"]

PROMPT_HISTORY_LOCK = threading.Lock()

FRAME_RATE = SETTINGS["video"]["FRAME_RATE"]

APPEND_GUIDE_CONTEXT_FRAMES = SETTINGS["video"]["APPEND_GUIDE_CONTEXT_FRAMES"]

LOCATION_REFERENCE_DURATION_SECONDS = SETTINGS["video"]["LOCATION_REFERENCE_DURATION_SECONDS"]

CHARACTER_REFERENCE_DURATION_SECONDS = SETTINGS["video"]["CHARACTER_REFERENCE_DURATION_SECONDS"]

CHARACTER_REFERENCE_SAMPLE_SECONDS = SETTINGS["video"]["CHARACTER_REFERENCE_SAMPLE_SECONDS"]

CHARACTER_REFERENCE_ASPECT_WIDTH = SETTINGS["video"]["CHARACTER_REFERENCE_ASPECT_WIDTH"]

CHARACTER_REFERENCE_ASPECT_HEIGHT = SETTINGS["video"]["CHARACTER_REFERENCE_ASPECT_HEIGHT"]

CHARACTER_REFERENCE_RATIO_SCALE_MULTIPLE = SETTINGS["video"]["CHARACTER_REFERENCE_RATIO_SCALE_MULTIPLE"]

MAX_COMFY_SEED = int(SETTINGS["video"]["MAX_COMFY_SEED"])

MAX_LLM_SEED = SETTINGS["video"]["MAX_LLM_SEED"]

COMFY_QUEUE_RETRIES = SETTINGS["video"]["COMFY_QUEUE_RETRIES"]

COMFY_QUEUE_RETRY_DELAY = SETTINGS["video"]["COMFY_QUEUE_RETRY_DELAY"]

COMFY_HISTORY_MAX_ERRORS = SETTINGS["video"]["COMFY_HISTORY_MAX_ERRORS"]

COMFY_HISTORY_RETRY_DELAY = SETTINGS["video"]["COMFY_HISTORY_RETRY_DELAY"]

COMFY_RENDER_TIMEOUT = SETTINGS["video"]["COMFY_RENDER_TIMEOUT"]

LLM_CONTEXT_TOKEN_BUDGET = SETTINGS["llm"]["defaults"]["LLM_CONTEXT_TOKEN_BUDGET"]

LLM_CONTEXT_SAFETY_TOKENS = SETTINGS["llm"]["defaults"]["LLM_CONTEXT_SAFETY_TOKENS"]

LLM_MIN_COMPLETION_TOKENS = SETTINGS["llm"]["defaults"]["LLM_MIN_COMPLETION_TOKENS"]

CHARS_PER_TOKEN_ESTIMATE = SETTINGS["llm"]["defaults"]["CHARS_PER_TOKEN_ESTIMATE"]

LLM_CONNECTION_RETRIES = SETTINGS["llm"]["defaults"]["LLM_CONNECTION_RETRIES"]

BENCHMARK_SEED = SETTINGS["llm"]["defaults"]["BENCHMARK_SEED"]

DEFAULT_VISUAL_STYLE = SETTINGS["llm"]["defaults"]["DEFAULT_VISUAL_STYLE"]

REASONING_BUDGET_MESSAGE = SETTINGS["llm"]["defaults"]["REASONING_BUDGET_MESSAGE"]

_SHARED_LLM_SETTINGS = {
    "seed": BENCHMARK_SEED,
    "reasoning_budget_message": REASONING_BUDGET_MESSAGE,
    "enable_thinking": SETTINGS["llm"]["defaults"]["ENABLE_THINKING"],
}

_LLM_PROFILES = {
    name: MappingProxyType({**_SHARED_LLM_SETTINGS, **profile})
    for name, profile in SETTINGS["llm"]["profiles"].items()
}

EXTRACTOR_LLM_SETTINGS = _LLM_PROFILES["EXTRACTOR_LLM_SETTINGS"]

LLM_DEFAULT_MAX_OUTPUT_TOKENS = SETTINGS["llm"]["defaults"]["LLM_DEFAULT_MAX_OUTPUT_TOKENS"]

LLM_DEFAULT_CONTEXT_TOKEN_BUDGET = LLM_CONTEXT_TOKEN_BUDGET

def _resolve_purpose_profile(entry):
    profile = _LLM_PROFILES[entry["profile"]]
    thinking = entry.get("thinking_budget_tokens", profile["thinking_budget_tokens"])
    if thinking == profile["thinking_budget_tokens"]:
        return profile
    return MappingProxyType({**profile, "thinking_budget_tokens": thinking})

LLM_PURPOSE_PROFILES = MappingProxyType({
    purpose: _resolve_purpose_profile(entry)
    for purpose, entry in SETTINGS["llm"]["purposes"].items()
})

LLM_PURPOSE_CONTEXT_TOKEN_BUDGETS = MappingProxyType({
    purpose: entry["context_token_budget"]
    for purpose, entry in SETTINGS["llm"]["purposes"].items()
    if entry.get("context_token_budget", LLM_DEFAULT_CONTEXT_TOKEN_BUDGET) != LLM_DEFAULT_CONTEXT_TOKEN_BUDGET
})

LLM_PURPOSE_MAX_OUTPUT_TOKENS = MappingProxyType({
    purpose: entry.get("max_tokens", LLM_DEFAULT_MAX_OUTPUT_TOKENS)
    for purpose, entry in SETTINGS["llm"]["purposes"].items()
})

DURATION_NODE_NAME = SETTINGS["comfyui"]["nodes"]["DURATION_NODE_NAME"]

DURATION_NODE_CLASS = SETTINGS["comfyui"]["nodes"]["DURATION_NODE_CLASS"]

PROMPT_NODE_NAME = SETTINGS["comfyui"]["nodes"]["PROMPT_NODE_NAME"]

NOISE_NODE_NAME = SETTINGS["comfyui"]["nodes"]["NOISE_NODE_NAME"]

SAVE_VIDEO_NODE_NAME = SETTINGS["comfyui"]["nodes"]["SAVE_VIDEO_NODE_NAME"]

SAVE_CONTINUATION_VIDEO_NODE_NAME = SETTINGS["comfyui"]["nodes"]["SAVE_CONTINUATION_VIDEO_NODE_NAME"]

LORA_NODE_NAME = SETTINGS["comfyui"]["nodes"]["LORA_NODE_NAME"]

RESOLUTION_NODE_NAME = SETTINGS["comfyui"]["nodes"]["RESOLUTION_NODE_NAME"]

SCHEDULER_NODE_NAME = SETTINGS["comfyui"]["nodes"]["SCHEDULER_NODE_NAME"]

MATH_NODE_NAME = SETTINGS["comfyui"]["nodes"]["MATH_NODE_NAME"]

LOAD_VIDEO_NODE_NAME = SETTINGS["comfyui"]["nodes"]["LOAD_VIDEO_NODE_NAME"]

LOCATION_REFERENCE_VIDEO_NODE_NAME = SETTINGS["comfyui"]["nodes"]["LOCATION_REFERENCE_VIDEO_NODE_NAME"]

CONDITIONER_NODE_NAME = SETTINGS["comfyui"]["nodes"]["CONDITIONER_NODE_NAME"]

H3_GUIDE_NODE_NAME = SETTINGS["comfyui"]["nodes"]["H3_GUIDE_NODE_NAME"]

VIDEO_VAE_NODE_NAME = SETTINGS["comfyui"]["nodes"]["VIDEO_VAE_NODE_NAME"]

AUDIO_VAE_NODE_NAME = SETTINGS["comfyui"]["nodes"]["AUDIO_VAE_NODE_NAME"]

QUALITY_NODE_NAME = SETTINGS["comfyui"]["nodes"]["QUALITY_NODE_NAME"]

STEPS_NODE_NAME = SETTINGS["comfyui"]["nodes"]["STEPS_NODE_NAME"]

INITIAL_REFERENCE_CONDITIONING_NODE_NAME = CONDITIONER_NODE_NAME

REFERENCE_IMAGE_NODE_NAMES = tuple(
    f"Reference Image {image_number}"
    for image_number in range(1, 7)
)

REFERENCE_IMAGE_OVERRIDES = {}

LORA_SPEC_PATTERN = re.compile(
    r"(?P<name>[^\s:]+):(?P<strength>[^\s:]+)",
    re.IGNORECASE,
)

BEAT_NUMBER_PATTERN = re.compile(
    r"^(?P<number>\d+)\.\s+(?P<text>.+)$",
)

_BEAT_INSTRUCTIONS = re.compile(
    r"(?ims)^[ \t]*beat_instructions[ \t]*:[ \t]*\["
    r"(?P<instructions>.*?)\][ \t]*(?:\n|$)"
)

_WARDROBE_COMPONENT_PATTERNS = {
    "upper": re.compile(
        r"(?i)\b(?:shirt|blouse|top|sweater|sweatshirt|hoodie|jacket|coat|"
        r"blazer|vest|waistcoat|tunic|jersey|cardigan|bodice|sleeve)s?\b"
    ),
    "lower": re.compile(
        r"(?i)\b(?:pants?|trousers?|jeans|shorts|skirt|leggings|slacks|"
        r"breeches|culottes|bottoms?|lower\s+garments?)\b"
    ),
    "footwear": re.compile(
        r"(?i)\b(?:shoes?|boots?|sneakers?|sandals?|heels?|loafers?|"
        r"slippers?|footwear)\b"
    ),
    "other": re.compile(
        r"(?i)\b(?:dress|gown|robe|jumpsuit|coveralls|overalls|hat|cap|"
        r"scarf|tie|belt|apron|gloves?|necklace|bracelet|watch|glasses|"
        r"accessor(?:y|ies))\b"
    ),
}

_WARDROBE_DESCRIPTION_RE = re.compile(
    r"(?i)\b(?:wears?|wearing|dressed\s+in|clad\s+in|draped\s+in|"
    r"outfitted\s+in|outfit\s+(?:consists?\s+of|comprises)|"
    r"two-piece\s+outfit\s+(?:consists?\s+of|with))\s+"
    r"(?P<items>[^.!?;\r\n]{1,240}?)(?="
    r"\s+(?:while|as|when)\b"
    r"|,\s+(?:as|while|when)\b"
    r"|,\s+(?=[^.!?;\r\n]{0,160}\b(?:raised|holding|carrying|"
    r"slung|running|kneeling|covered|camera\s+(?:pans?|tracks?|"
    r"zooms?|follows?|circles?|pulls?|pushes?)\b))"
    r"|[.!?;\r\n]|$)"
)

_WARDROBE_ACTION_BOUNDARY_RE = re.compile(
    r"(?i)(?:,\s*|\s+)\b(?:while|as|when|then|before|after|"
    r"stands?|sits?|walks?|runs?|moves?|turns?|looks?|holds?|carries?|"
    r"raises?|lowers?(?!\s+garments?\b)(?!\s*:)|reaches?|speaks?|says?|"
    r"enters?|exits?|flips?|cooks?|fries?|stirs?|serves?|places?|"
    r"picks?|sets?|grabs?|pushes?|pulls?|swings?|shoots?|strikes?|"
    r"kicks?|steps?)\b.*$"
)

_WARDROBE_FIELDS = ("upper", "lower", "footwear", "other")

def generate_random_seed():
    return secrets.randbelow(MAX_COMFY_SEED) + 1

def generate_random_llm_seed():
    return secrets.randbelow(MAX_LLM_SEED) + 1

def h3_frame_count_for_duration(duration):
    """Return H3's aligned 24-fps frame count (17n+5 constraint)."""

    base_frames = max(5, round(float(duration) * FRAME_RATE))
    return base_frames + (5 - (base_frames % 17)) % 17

def _align_h3_frame_count(frame_count):
    """Snap a requested frame count upward to H3's 17k+5 temporal grid."""
    frame_count = max(5, int(math.ceil(float(frame_count))))
    return frame_count + (5 - (frame_count % 17)) % 17

def h3_guide_render_frame_count(
    delivered_duration,
    context_frames=APPEND_GUIDE_CONTEXT_FRAMES,
):
    """Return raw H3 frames needed for a delivered clip plus pinned guide head."""
    delivered_frames = h3_frame_count_for_duration(delivered_duration)
    return _align_h3_frame_count(delivered_frames + int(context_frames))

def h3_guide_render_duration(
    delivered_duration,
    context_frames=APPEND_GUIDE_CONTEXT_FRAMES,
):
    """Return raw render duration that can contain the guide plus delivery."""
    return h3_guide_render_frame_count(delivered_duration, context_frames) / FRAME_RATE

def h3_guide_tail_window(
    video_path,
    context_frames=APPEND_GUIDE_CONTEXT_FRAMES,
):
    """Return the exact final native-guide window from a rendered video."""
    frame_count = get_video_frame_count(video_path)
    requested = min(frame_count, int(context_frames))
    if requested < 5:
        raise RuntimeError(
            f"Previous video has only {frame_count} frames; native H3 continuation "
            "needs at least 5 guide frames."
        )
    guide_frames = requested
    while guide_frames >= 5 and guide_frames % 17 != 5:
        guide_frames -= 1
    if guide_frames < 5:
        raise RuntimeError(
            f"Could not derive a valid H3 guide window from {frame_count} frames."
        )
    return frame_count - guide_frames, guide_frames

def validate_runtime_environment():
    missing = [
        tool for tool in ("ffmpeg", "ffprobe")
        if shutil.which(tool) is None
    ]
    if missing:
        raise RuntimeError(
            "Required command-line tool(s) not found on PATH: "
            + ", ".join(missing)
        )
    if not os.path.isdir(COMFY_OUTPUT):
        raise FileNotFoundError(
            f"ComfyUI output folder not found: {COMFY_OUTPUT}"
        )

def load_text_file(path, required=True):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        if required:
            raise FileNotFoundError(f"Required file not found: {path}") from None
        return ""

def load_phrase_exclusions(path=PHRASE_EXCLUSIONS_FILE):
    """Load distinct, nonblank newline-delimited beat exclusions."""
    raw = load_text_file(path, required=False)
    exclusions = []
    seen = set()
    for raw_line in raw.splitlines():
        exclusion = " ".join(raw_line.split()).strip()
        key = exclusion.casefold()
        if exclusion and key not in seen:
            exclusions.append(exclusion)
            seen.add(key)
    return exclusions

def load_workflow(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            workflow = json.load(f)
    except FileNotFoundError:
        raise FileNotFoundError(f"Workflow file not found: {path}") from None
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"Workflow is invalid JSON: {path} "
            f"(line {e.lineno}, column {e.colno})"
        ) from e

    if not isinstance(workflow, dict):
        raise RuntimeError(f"Workflow must contain a JSON object: {path}")

    apply_reference_image_overrides(workflow, f"workflow '{path}'")
    return workflow

def configure_reference_image_overrides(arguments):
    """Set the six optional command-line image overrides for this process."""

    global REFERENCE_IMAGE_OVERRIDES
    overrides = {}
    for image_number in range(1, 7):
        value = getattr(arguments, f"image{image_number}", None)
        if value is None:
            continue
        value = str(value).strip()
        if not value:
            raise ValueError(f"--image{image_number} must not be empty.")
        overrides[image_number] = value
    REFERENCE_IMAGE_OVERRIDES = overrides
    return dict(overrides)

def apply_reference_image_overrides(workflow, workflow_label):
    """Apply configured CLI image paths to named LoadImage nodes."""

    for image_number, image_path in REFERENCE_IMAGE_OVERRIDES.items():
        node_name = f"Reference Image {image_number}"
        _, image_node = find_workflow_node(
            workflow,
            node_name,
            workflow_label,
            "LoadImage",
        )
        image_node.setdefault("inputs", {})["image"] = image_path
        # An explicit CLI override enables this numbered reference slot.
        _, destination, input_names = _reference_destination(
            workflow, workflow_label, "initial",
        )
        container, key = _reference_input_container(destination, input_names[image_number - 1])
        node_id, _ = find_workflow_node(workflow, node_name, workflow_label, "LoadImage")
        container[key] = [node_id, 0]
    return workflow

def _resolve_comfy_input_image(image_name, input_directory):
    """Resolve a LoadImage value while tolerating ComfyUI's folder suffix."""

    cleaned = re.sub(
        r"\s+\[(?:input|output|temp)\]\s*$",
        "",
        str(image_name or ""),
        flags=re.IGNORECASE,
    ).strip()
    if not cleaned:
        return ""
    cleaned = os.path.expandvars(os.path.expanduser(cleaned))
    if os.path.isabs(cleaned):
        return os.path.abspath(cleaned)
    return os.path.abspath(os.path.join(input_directory, cleaned))

def _validate_comfy_input_image(image_name, input_directory):
    """Return a resolved path and a decode error for a ComfyUI image input."""

    image_path = _resolve_comfy_input_image(image_name, input_directory)
    if not image_path or not os.path.isfile(image_path):
        return image_path, "file was not found"
    try:
        with Image.open(image_path) as image:
            image.verify()
    except (OSError, SyntaxError, UnidentifiedImageError, ValueError) as error:
        return image_path, f"image decoder rejected the file: {error}"
    return image_path, None

def _reference_destination(workflow, workflow_label, workflow_kind):
    """Return the reference target node and its six exact input names."""

    if workflow_kind in {"initial", "append"}:
        destination_name = INITIAL_REFERENCE_CONDITIONING_NODE_NAME
        destination_class = "MiniMaxH3ReferenceToVideo"
        input_names = [f"ref_images.ref_image_{number}" for number in range(6)]
    else:
        raise ValueError(f"Unknown workflow kind: {workflow_kind!r}")

    _, destination = find_workflow_node(
        workflow,
        destination_name,
        workflow_label,
        destination_class,
    )
    return destination_name, destination, input_names

def _reference_input_container(destination, input_name):
    """Return the actual input mapping and key for flat or nested API JSON."""

    inputs = destination["inputs"]
    if input_name in inputs or "." not in input_name:
        return inputs, input_name
    container_name, leaf_name = input_name.split(".", 1)
    nested = inputs.get(container_name)
    if isinstance(nested, dict):
        return nested, leaf_name
    return inputs, input_name

def _is_reference_placeholder(image_name):
    """Template images never condition generated subjects."""
    cleaned = re.sub(r"\s+\[(?:input|output|temp)\]\s*$", "", str(image_name or ""), flags=re.I)
    return cleaned.strip().replace("\\", "/").rsplit("/", 1)[-1].lower() in {"0.jpg", "0.png"}

def prune_missing_reference_images(
    workflow,
    workflow_label,
    workflow_kind,
    input_directory=None,
    excluded_picture_ids=None,
    return_picture_slot_map=False,
):
    """Preserve selected references and disconnect unusable ones before queueing."""

    input_directory = os.path.abspath(input_directory or COMFY_INPUT)
    destination_name, destination, input_names = _reference_destination(
        workflow,
        workflow_label,
        workflow_kind,
    )
    removed = []
    excluded = {
        int(value)
        for value in (excluded_picture_ids or ())
        if str(value).isdigit() and 1 <= int(value) <= 6
    }

    for image_number, (node_name, input_name) in enumerate(
        zip(REFERENCE_IMAGE_NODE_NAMES, input_names),
        start=1,
    ):
        node_id, image_node = find_workflow_node(
            workflow,
            node_name,
            workflow_label,
            "LoadImage",
        )
        image_name = image_node["inputs"].get("image")
        container, leaf_name = _reference_input_container(destination, input_name)
        image_path, decode_error = _validate_comfy_input_image(
            image_name,
            input_directory,
        )
        if container.get(leaf_name) is None:
            decode_error = "reference slot is disconnected"
        if _is_reference_placeholder(image_name):
            decode_error = "placeholder image"
        if image_number in excluded:
            decode_error = "excluded by continuity state"
        if decode_error is None:
            expected_connection = [node_id, 0]
            if container.get(leaf_name) != expected_connection:
                container[leaf_name] = expected_connection
                console_log(
                    f"{workflow_label} connected Reference Image {image_number} "
                    f"to '{destination_name}.{input_name}'."
                )
            continue

        connection = container.get(leaf_name)
        if connection is not None:
            del container[leaf_name]
        removed.append(image_number)

    if return_picture_slot_map:
        picture_slot_map = {
            picture_number: picture_number
            for picture_number in range(1, 7)
            if picture_number not in removed
        }
        return removed, picture_slot_map
    return removed

def verify_global_loras(global_loras, lora_directory=None):
    """Verify that command-line LoRAs exist in ComfyUI's LoRA directory."""

    lora_directory = os.path.abspath(lora_directory or LORA_DIRECTORY)
    for lora_name, strength in normalize_lora_list(global_loras):
        relative_name = re.sub(r"[\\/]+", lambda _match: os.sep, lora_name)
        lora_path = os.path.abspath(os.path.join(lora_directory, relative_name))
        try:
            is_within_lora_directory = (
                os.path.commonpath((lora_directory, lora_path))
                == lora_directory
            )
        except ValueError:
            is_within_lora_directory = False
        if not is_within_lora_directory:
            raise ValueError(
                f"Global LoRA must be relative to {lora_directory}: {lora_name!r}."
            )
        if not os.path.isfile(lora_path):
            raise FileNotFoundError(
                f"Global LoRA not found: {lora_name!r} (expected {lora_path})"
            )
        console_log(f"Global LoRA {lora_name}:{strength:g} verified.")

def infer_subject_gender(definition, subject_name=None):
    """Read a Subject gender from definition prose, defaulting unknown to N/A."""
    text = str(definition or "")
    if subject_name:
        windows = []
        for match in re.finditer(re.escape(str(subject_name)), text, re.I):
            windows.append(text[max(0, match.start() - 100):match.end() + 100])
        text = " ".join(windows)
    if re.search(r"(?i)\b(?:male|man|boy|he|him)\b", text):
        return "male"
    elif re.search(r"(?i)\b(?:female|woman|girl|she|her)\b", text):
        return "female"
    return "N/A"

def parse_subject_registry(subject_definitions):
    """Parse independent name, gender, Picture, and speaker mappings."""
    registry = {}
    raw_lines = [
        line.strip() for line in str(subject_definitions or "").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for line in raw_lines:
        match = re.match(
            r"(?i)^\s*<Subject\s+(?P<subject>\d+)>\s+is\s+"
            r"(?P<name>[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)*?)"
            r"(?:\s*,\s+|\s+\(S\d+\)\s*(?:,\s+|\.\s*(?=\S|$))|\.\s*(?=\S|$))",
            line,
        )
        if match is None:
            match = re.match(
                r"(?i)^\s*(?:<\s*)?Picture\s+(?P<picture>\d+)\s*(?:>\s*)?"
                r"(?:\(from\s+Shot\s+\d+\)\s+)?is\s+"
                r"(?P<name>[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)*)"
                r"(?:\s+and\s+aligns\s+with\s+the\s+\d+(?:\.\d+)?-second\s+"
                r"mark\s+of\s+the\s+target\s+video)?\.\s*$",
                line,
            )
            if match is not None:
                subject_id = int(match.group("picture"))
                name = match.group("name").strip()
                picture_ids = [subject_id]
                speaker_id = f"S{subject_id}"
        else:
            subject_id = int(match.group("subject"))
            name = match.group("name").strip()
            picture_ids = [
                int(value)
                for value in re.findall(r"(?i)<Picture\s+(\d+)>", line)
            ]
            picture_ids = list(dict.fromkeys(picture_ids))
            speaker_id = (
                f"S{speaker}"
                if (speaker := next(iter(re.findall(r"(?i)\(S(\d+)\)", line)), None))
                else f"S{subject_id}"
            )
        if match is None:
            continue
        picture_ids = list(dict.fromkeys(picture_ids))
        if subject_id in registry:
            raise ValueError(f"Duplicate subject ID: {subject_id}")
        if any(item["name"].lower() == name.lower() for item in registry.values()):
            # A generated-video Subject can be re-derived into the prompt
            # registry. Keep the first definition because it is the
            # established identity, and ignore the duplicate so this
            # recoverable collision does not abort generation.
            console_log(
                f"WARNING: duplicate subject name {name!r}; keeping the first "
                "registered identity and ignoring the duplicate.",
                flush=True,
            )
            continue
        if speaker_id and any(
            item.get("speaker_id") == speaker_id for item in registry.values()
        ):
            raise ValueError(f"Duplicate speaker ID: {speaker_id}")
        registry_record = {
            "name": name,
            "gender": infer_subject_gender(line),
            "picture_ids": picture_ids,
            "picture_id": picture_ids[0] if picture_ids else None,
            "speaker_id": speaker_id,
        }
        origin_match = re.search(
            r"(?i)\b(?:created|established)\s+in\s+generated\s+video\s+"
            r"segment\s+(\d+)",
            line,
        )
        if origin_match:
            registry_record["origin_segment"] = int(origin_match.group(1))
        registry[subject_id] = registry_record
    #if len(registry) != len(raw_lines):
    #    raise ValueError(
    #        "Every subject definition must declare one <Subject N> and "
    #        "one <Picture N> mapping."
    #    )
    return registry

def _english_join(items):
    items = [str(item).strip() for item in items if str(item).strip()]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"

def load_canonical_data(path=None):
    """Load optional canonical character information; missing or blank means disabled."""
    return load_text_file(
        CANONICAL_DATA_FILE if path is None else path, required=False
    ).strip()

def find_workflow_node(workflow, node_name, workflow_label, expected_class_type=None):
    matches = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        meta = node.get("_meta", {})
        if isinstance(meta, dict) and meta.get("title") == node_name:
            matches.append((node_id, node))

    if not matches and node_name == LOAD_VIDEO_NODE_NAME:
        matches = [
            (node_id, node)
            for node_id, node in workflow.items()
            if isinstance(node, dict)
            and node.get("class_type") == "VHS_LoadVideoPath"
            and isinstance(node.get("inputs"), dict)
        ]
    if not matches:
        raise WorkflowConfigurationError(
            f"{workflow_label} is missing the ComfyUI node named '{node_name}'."
        )
    if len(matches) > 1:
        raise WorkflowConfigurationError(
            f"{workflow_label} contains multiple nodes named '{node_name}'."
        )

    node_id, node = matches[0]
    if expected_class_type and node.get("class_type") != expected_class_type:
        raise WorkflowConfigurationError(
            f"Node '{node_name}' has type '{node.get('class_type')}', "
            f"expected '{expected_class_type}'."
        )
    if not isinstance(node.get("inputs"), dict):
        raise WorkflowConfigurationError(
            f"Node '{node_name}' has no valid inputs object."
        )

    return node_id, node

def set_node_input(
    workflow,
    node_name,
    input_name,
    value,
    workflow_label,
    expected_class_type=None
):
    _, node = find_workflow_node(
        workflow,
        node_name,
        workflow_label,
        expected_class_type
    )
    if input_name not in node["inputs"]:
        raise WorkflowConfigurationError(
            f"Node '{node_name}' in {workflow_label} is missing input '{input_name}'."
        )
    node["inputs"][input_name] = value

def find_duration_node(workflow, workflow_label):
    """Resolve the duration control used by initial and native Guide workflows."""
    node_id, node = find_workflow_node(
        workflow, DURATION_NODE_NAME, workflow_label, DURATION_NODE_CLASS
    )
    return node_id, node, DURATION_NODE_NAME, DURATION_NODE_CLASS

def set_duration_input(workflow, workflow_label, duration):
    """Set duration on whichever supported duration node the workflow exports."""

    _node_id, node, _node_name, _class_type = find_duration_node(
        workflow, workflow_label
    )
    if "value" not in node.get("inputs", {}):
        raise WorkflowConfigurationError(
            f"The duration node in {workflow_label} is missing input 'value'."
        )
    node["inputs"]["value"] = duration

def validate_named_connection(
    workflow,
    destination_name,
    input_name,
    source_name,
    output_index,
    workflow_label
):
    source_id, _ = find_workflow_node(
        workflow,
        source_name,
        workflow_label
    )
    _, destination = find_workflow_node(
        workflow,
        destination_name,
        workflow_label
    )
    container, leaf_name = _reference_input_container(destination, input_name)
    connection = container.get(leaf_name)

    if (
        not isinstance(connection, list)
        or len(connection) != 2
        or str(connection[0]) != str(source_id)
        or connection[1] != output_index
    ):
        raise WorkflowConfigurationError(
            f"'{input_name}' on '{destination_name}' must connect to "
            f"output {output_index} of '{source_name}' in {workflow_label}."
        )

def connect_named_connection(
    workflow,
    destination_name,
    input_name,
    source_name,
    output_index,
    workflow_label,
):
    """Connect a named node output, supporting ComfyUI autogrow inputs."""

    source_id, _ = find_workflow_node(
        workflow,
        source_name,
        workflow_label,
    )
    _, destination = find_workflow_node(
        workflow,
        destination_name,
        workflow_label,
    )
    container, leaf_name = _reference_input_container(destination, input_name)
    container[leaf_name] = [source_id, output_index]

def build_location_reference_h3_prompt(setting_description):
    """Build the character-free three-second persistent location reference prompt."""
    setting = str(setting_description or "").strip()
    if not setting:
        raise ValueError("Location reference requires a setting description.")
    return (
        "subject_definitions: N/A\n\n"
        "detailed_description:\n\n"
        "[Shot 1] The camera is a medium shot of an empty "
        "location. It is a 3-second, full 360 orbital camera shot of the location:\n\n"
        "Preserve any historical period, culture, and genre stated below as visible "
        "design constraints. A medieval fantasy tavern must look medieval and fantasy, "
        "with no modern fixtures or period-neutral redesign. Preserve the listed layout "
        "and fixed objects without adding unrelated props.\n\n"
        f"{setting}\n\n"
        "overall_soundscape: N/A\n\n"
        "non_diegetic_music: N/A\n"
    )

def _new_location_reference_loader(workflow, video_path):
    node_id = _next_workflow_node_id(workflow)
    inputs = {
        "video": os.path.abspath(os.fspath(video_path)),
        "force_rate": 0,
        "custom_width": 0,
        "custom_height": 0,
        "frame_load_cap": 0,
        "skip_first_frames": 0,
        "select_every_nth": 1,
        "format": "H3",
    }
    workflow[node_id] = {
        "inputs": inputs,
        "class_type": "VHS_LoadVideoPath",
        "_meta": {"title": LOCATION_REFERENCE_VIDEO_NODE_NAME},
    }
    return node_id

def _validate_location_reference_path(video_path):
    path = os.path.abspath(os.fspath(video_path))
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise FileNotFoundError(
            f"Location reference video is missing or empty: {path}"
        )
    return path

def connect_location_reference_video(
    workflow,
    workflow_label,
    video_path,
    *,
    reuse_existing_loader=False,
):
    """Attach persistent spatial memory to a ReferenceToVideo conditioner."""
    path = _validate_location_reference_path(video_path)
    if reuse_existing_loader:
        loader_id, loader = find_workflow_node(
            workflow,
            LOAD_VIDEO_NODE_NAME,
            workflow_label,
            "VHS_LoadVideoPath",
        )
        loader["inputs"].update({
            "video": path,
            "format": "H3",
            "skip_first_frames": 0,
            "frame_load_cap": 0,
            "select_every_nth": 1,
        })
    else:
        loader_id = _new_location_reference_loader(workflow, path)

    _, conditioning = find_workflow_node(
        workflow,
        INITIAL_REFERENCE_CONDITIONING_NODE_NAME,
        workflow_label,
        "MiniMaxH3ReferenceToVideo",
    )
    inputs = conditioning.setdefault("inputs", {})
    inputs["ref_videos.ref_video_0"] = [loader_id, 0]
    # Spatial memory only: do not let the location clip's generated soundtrack
    # influence story audio.
    inputs.pop("ref_video_audios.ref_video_audio_0", None)
    if isinstance(inputs.get("ref_video_audios"), dict):
        inputs["ref_video_audios"].pop("ref_video_audio_0", None)
    return loader_id

def _ensure_append_guide_node(workflow, workflow_label):
    """Return one native MiniMaxH3AddGuide node, adding it when absent."""
    matches = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        title = node.get("_meta", {}).get("title")
        if title == H3_GUIDE_NODE_NAME or node.get("class_type") == "MiniMaxH3AddGuide":
            matches.append((str(node_id), node))
    if len(matches) > 1:
        raise WorkflowConfigurationError(
            f"{workflow_label} contains multiple native H3 guide nodes."
        )
    if matches:
        node_id, node = matches[0]
        if node.get("class_type") != "MiniMaxH3AddGuide":
            raise WorkflowConfigurationError(
                f"Node '{H3_GUIDE_NODE_NAME}' has type {node.get('class_type')!r}, "
                "expected 'MiniMaxH3AddGuide'."
            )
        node.setdefault("_meta", {})["title"] = H3_GUIDE_NODE_NAME
        node.setdefault("inputs", {})
        return node_id, node
    node_id = _next_workflow_node_id(workflow)
    node = {
        "inputs": {"frame_idx": 0},
        "class_type": "MiniMaxH3AddGuide",
        "_meta": {"title": H3_GUIDE_NODE_NAME},
    }
    workflow[node_id] = node
    return node_id, node

def connect_append_workflow_inputs(workflow, workflow_label):
    """Use Ref2V only for Pictures and native Add Guide for continuation."""
    conditioning_id, conditioning = find_workflow_node(
        workflow,
        INITIAL_REFERENCE_CONDITIONING_NODE_NAME,
        workflow_label,
        "MiniMaxH3ReferenceToVideo",
    )
    load_video_id, _ = find_workflow_node(
        workflow, LOAD_VIDEO_NODE_NAME, workflow_label, "VHS_LoadVideoPath",
    )
    video_vae_id, _ = find_workflow_node(
        workflow, VIDEO_VAE_NODE_NAME, workflow_label, "VAELoader",
    )
    audio_vae_id, _ = find_workflow_node(
        workflow, AUDIO_VAE_NODE_NAME, workflow_label, "VAELoader",
    )
    guide_id, guide = _ensure_append_guide_node(workflow, workflow_label)

    inputs = conditioning.setdefault("inputs", {})
    inputs.pop("ref_videos.ref_video_0", None)
    inputs.pop("ref_video_audios.ref_video_audio_0", None)
    if isinstance(inputs.get("ref_videos"), dict):
        inputs["ref_videos"].pop("ref_video_0", None)
    if isinstance(inputs.get("ref_video_audios"), dict):
        inputs["ref_video_audios"].pop("ref_video_audio_0", None)

    guide["inputs"].update({
        "positive": [conditioning_id, 0],
        "vae": [video_vae_id, 0],
        "audio_vae": [audio_vae_id, 0],
        "latent": [conditioning_id, 1],
        "image": [load_video_id, 0],
        "audio": [load_video_id, 2],
        "frame_idx": 0,
    })
    connect_named_connection(
        workflow,
        "Basic Guider",
        "conditioning",
        H3_GUIDE_NODE_NAME,
        0,
        workflow_label,
    )
    connect_named_connection(
        workflow,
        "SamplerCustomAdvanced",
        "latent_image",
        INITIAL_REFERENCE_CONDITIONING_NODE_NAME,
        1,
        workflow_label,
    )
    return guide_id

def validate_workflow_controls(workflow, workflow_label):
    """Check shared render controls without replacing their downstream links."""
    find_workflow_node(workflow, QUALITY_NODE_NAME, workflow_label, "FloatConstant")
    find_workflow_node(workflow, STEPS_NODE_NAME, workflow_label, "INTConstant")
    validate_named_connection(
        workflow, RESOLUTION_NODE_NAME, "megapixels", QUALITY_NODE_NAME, 0,
        workflow_label,
    )
    validate_named_connection(
        workflow, SCHEDULER_NODE_NAME, "steps", STEPS_NODE_NAME, 0,
        workflow_label,
    )

def validate_workflow(workflow, workflow_label, is_append=False):
    validate_workflow_controls(workflow, workflow_label)
    _duration_id, duration_node, duration_name, _duration_class = find_duration_node(
        workflow, workflow_label
    )
    if duration_name != DURATION_NODE_NAME:
        duration_node.setdefault("_meta", {})["title"] = DURATION_NODE_NAME
    required = (
        (PROMPT_NODE_NAME, "DPRandomGenerator"),
        (NOISE_NODE_NAME, "RandomNoise"),
        (SAVE_VIDEO_NODE_NAME, "SaveVideo")
    )
    for name, class_type in required:
        find_workflow_node(workflow, name, workflow_label, class_type)
    if not is_append:
        find_workflow_node(
            workflow, RESOLUTION_NODE_NAME, workflow_label, "ResolutionSelector"
        )
        return

    find_workflow_node(
        workflow, LOAD_VIDEO_NODE_NAME, workflow_label, "VHS_LoadVideoPath"
    )
    _, conditioning = find_workflow_node(
        workflow,
        INITIAL_REFERENCE_CONDITIONING_NODE_NAME,
        workflow_label,
        "MiniMaxH3ReferenceToVideo",
    )
    connect_append_workflow_inputs(workflow, workflow_label)
    find_workflow_node(
        workflow, H3_GUIDE_NODE_NAME, workflow_label, "MiniMaxH3AddGuide"
    )
    for stale_name in (
        "ref_videos.ref_video_0",
        "ref_video_audios.ref_video_audio_0",
    ):
        if stale_name in conditioning.get("inputs", {}):
            raise WorkflowConfigurationError(
                f"{workflow_label} still routes previous video through Ref2V input "
                f"{stale_name!r}; append continuation must use native Add Guide."
            )

    required_connections = (
        (MATH_NODE_NAME, "values.a", DURATION_NODE_NAME, 0),
        (INITIAL_REFERENCE_CONDITIONING_NODE_NAME, "length", MATH_NODE_NAME, 1),
        (INITIAL_REFERENCE_CONDITIONING_NODE_NAME, "prompt", PROMPT_NODE_NAME, 0),
        (H3_GUIDE_NODE_NAME, "positive", INITIAL_REFERENCE_CONDITIONING_NODE_NAME, 0),
        (H3_GUIDE_NODE_NAME, "vae", VIDEO_VAE_NODE_NAME, 0),
        (H3_GUIDE_NODE_NAME, "latent", INITIAL_REFERENCE_CONDITIONING_NODE_NAME, 1),
        (H3_GUIDE_NODE_NAME, "image", LOAD_VIDEO_NODE_NAME, 0),
        ("Basic Guider", "conditioning", H3_GUIDE_NODE_NAME, 0),
        ("SamplerCustomAdvanced", "latent_image", INITIAL_REFERENCE_CONDITIONING_NODE_NAME, 1),
        ("Create Video", "images", "VAE Decode", 0),
        ("Create Video", "audio", "VAE Decode Audio", 0),
        (SAVE_VIDEO_NODE_NAME, "video", "Create Video", 0),
    )
    for args in required_connections:
        validate_named_connection(
            workflow, *args, workflow_label=workflow_label
        )

def normalize_lora_list(loras):
    normalized = []
    for lora in loras or ():
        if not isinstance(lora, (list, tuple)) or len(lora) != 2:
            raise ValueError(
                f"Invalid LoRA {lora!r}; expected (lora_name, strength)."
            )
        name = str(lora[0]).strip()
        if not name or re.search(r"[\s:]", name):
            raise ValueError(f"Invalid LoRA name: {lora[0]!r}.")
        try:
            strength = float(lora[1])
        except (TypeError, ValueError) as error:
            raise ValueError(f"Invalid LoRA strength: {lora[1]!r}.") from error
        if not math.isfinite(strength):
            raise ValueError(f"LoRA strength must be finite: {lora[1]!r}.")
        normalized.append((name, strength))
    return normalized

def configure_lora_chain(workflow, loras, workflow_label):
    """Replace the workflow's placeholder with an exact ordered LoRA chain."""
    loras = normalize_lora_list(loras)
    placeholder_matches = [
        (node_id, node)
        for node_id, node in workflow.items()
        if isinstance(node, dict)
        and node.get("_meta", {}).get("title") == LORA_NODE_NAME
        and node.get("class_type") == "LoraLoaderModelOnly"
    ]
    if not placeholder_matches:
        if not loras:
            return workflow
        raise RuntimeError(
            f"{workflow_label} has no '{LORA_NODE_NAME}' placeholder for "
            "user-requested LoRA injection."
        )
    if len(placeholder_matches) != 1:
        raise RuntimeError(
            f"{workflow_label} contains multiple '{LORA_NODE_NAME}' placeholders."
        )
    placeholder_id, placeholder = placeholder_matches[0]
    source_connection = placeholder.get("inputs", {}).get("model")
    if (
        not isinstance(source_connection, list)
        or len(source_connection) != 2
        or source_connection[1] != 0
        or str(source_connection[0]) not in {str(node_id) for node_id in workflow}
    ):
        raise RuntimeError(
            f"Node '{LORA_NODE_NAME}' in {workflow_label} must have a model "
            "input connected to output 0 of its upstream model node."
        )

    consumers = []
    for node_id, node in workflow.items():
        if str(node_id) == str(placeholder_id):
            continue
        for input_name, value in node.get("inputs", {}).items():
            if (
                isinstance(value, list)
                and len(value) == 2
                and str(value[0]) == str(placeholder_id)
                and value[1] == 0
            ):
                consumers.append((node, input_name))
    if not consumers:
        raise RuntimeError(
            f"Node '{LORA_NODE_NAME}' in {workflow_label} has no model consumers."
        )

    if not loras:
        for consumer, input_name in consumers:
            consumer["inputs"][input_name] = copy.deepcopy(source_connection)
        del workflow[placeholder_id]
        return workflow

    placeholder_template = copy.deepcopy(placeholder)
    placeholder["inputs"]["lora_name"] = loras[0][0]
    placeholder["inputs"]["strength_model"] = loras[0][1]
    last_lora_id = str(placeholder_id)
    numeric_ids = []
    for node_id in workflow:
        try:
            numeric_ids.append(int(node_id))
        except (TypeError, ValueError):
            continue
    if not numeric_ids:
        raise RuntimeError(f"{workflow_label} contains no numeric ComfyUI node IDs.")
    next_node_id = max(numeric_ids) + 1

    for lora_number, (lora_name, strength) in enumerate(loras[1:], start=2):
        while str(next_node_id) in workflow:
            next_node_id += 1
        node_id = str(next_node_id)
        next_node_id += 1
        node = copy.deepcopy(placeholder_template)
        node["inputs"]["model"] = [last_lora_id, 0]
        node["inputs"]["lora_name"] = lora_name
        node["inputs"]["strength_model"] = strength
        node.setdefault("_meta", {})["title"] = f"{LORA_NODE_NAME} {lora_number}"
        workflow[node_id] = node
        last_lora_id = node_id

    for consumer, input_name in consumers:
        consumer["inputs"][input_name] = [last_lora_id, 0]
    return workflow

def parse_lora_spec(raw_spec):
    spec = str(raw_spec or "").strip()
    match = LORA_SPEC_PATTERN.fullmatch(spec)
    if match is None:
        raise argparse.ArgumentTypeError(
            f"Invalid LoRA {raw_spec!r}; expected [lora_name]:[strength]."
        )
    try:
        strength = float(match.group("strength"))
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"Invalid LoRA strength in {raw_spec!r}."
        ) from error
    if not math.isfinite(strength):
        raise argparse.ArgumentTypeError(
            f"LoRA strength must be finite in {raw_spec!r}."
        )
    return match.group("name"), strength

def parse_beats_content(raw):
    """Read the new pipeline's plain-text, optionally numbered beat list."""
    beats = []
    for line in raw.splitlines():
        beat = line.strip()
        if not beat:
            continue
        if re.match(r"(?i)^#\s*phase\s+\d+", beat) or re.search(r"(?i)(?:^|\s)--lora\b", beat):
            raise ValueError("Legacy phase/per-beat LoRA directives are unsupported; use plain beats and CLI --lora.")
        if beat.startswith("#"):
            continue
        match = BEAT_NUMBER_PATTERN.fullmatch(beat)
        if match:
            expected = len(beats) + 1
            if int(match.group("number")) != expected:
                raise ValueError(f"Expected beat {expected}, found {match.group('number')}.")
            beat = match.group("text").strip()
        beats.append(beat)
    return beats

def load_beats(path):
    raw = load_text_file(path, required=True)
    return parse_beats_content(raw)

class LLMConnectionError(RuntimeError):
    """The LLM endpoint remained unreachable after the connection budget."""

class BeatGenerationError(RuntimeError):
    """Legacy beat-generation exception retained for import compatibility."""

def raise_for_llm_host_status(response):
    """Raise an HTTP error that preserves LLM host's useful response body."""
    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        body = str(getattr(response, "text", "") or "").strip()
        if len(body) > 2000:
            body = body[:2000] + "... [truncated]"
        detail = f"{error}"
        if body:
            detail += f"; LLM host response: {body}"
        raise requests.HTTPError(
            detail,
            request=getattr(error, "request", None),
            response=response
        ) from error

def _prompt_history_messages(messages):
    """Return messages in a line-preserving representation.

    Older history written by the line-array representation is joined back into
    the original content while it is being loaded.
    """
    readable_messages = []
    for message in messages or []:
        if not isinstance(message, dict):
            readable_messages.append(message)
            continue
        readable_message = dict(message)
        content = readable_message.get("content")
        if isinstance(content, list) and all(
            isinstance(line, str) for line in content
        ):
            readable_message["content"] = "\n".join(content)
        readable_messages.append(readable_message)
    return readable_messages

_PROMPT_HISTORY_CONTENT_HEADER = re.compile(
    r"<<<PROMPT_HISTORY_CONTENT (?P<index>\d+) LENGTH (?P<length>\d+)>>>\n"
)

_PROMPT_HISTORY_TEXT_FIELDS = ("content", "reasoning_content", "reasoning", "reasoning_text", "thinking")

def _prompt_history_record_with_raw_content(record, content_blocks):
    """Replace string content with references and return its raw content."""
    record = dict(record)
    messages = []
    for message in record.get("messages", []):
        if not isinstance(message, dict):
            messages.append(message)
            continue
        message = dict(message)
        for field in _PROMPT_HISTORY_TEXT_FIELDS:
            content = message.get(field)
            if isinstance(content, str):
                content_index = len(content_blocks)
                content_blocks.append(content)
                message[field] = {
                    "__prompt_history_content__": content_index,
                    "length": len(content),
                }
        messages.append(message)
    record["messages"] = messages
    return record

def _write_prompt_history_records(history_file, records):
    """Write records with message content in unescaped raw text blocks."""
    separator = "=" * 72
    content_blocks = []
    rendered_records = []
    for record in records:
        record_content_blocks = []
        rendered_record = _prompt_history_record_with_raw_content(
            record, content_blocks
        )
        for message in rendered_record.get("messages", []):
            if isinstance(message, dict):
                for field in _PROMPT_HISTORY_TEXT_FIELDS:
                    content = message.get(field)
                    if isinstance(content, dict) and "__prompt_history_content__" in content:
                        record_content_blocks.append(content["__prompt_history_content__"])
        rendered_records.append((rendered_record, record_content_blocks))

    for record, record_content_blocks in rendered_records:
        history_file.write(separator + "\n")
        json.dump(record, history_file, ensure_ascii=False, indent=2)
        history_file.write("\n")
        for content_index in record_content_blocks:
            content = content_blocks[content_index]
            history_file.write(
                f"<<<PROMPT_HISTORY_CONTENT {content_index} "
                f"LENGTH {len(content)}>>>\n"
            )
            history_file.write(content)
            if not content.endswith("\n"):
                history_file.write("\n")
            history_file.write(
                f"<<<END_PROMPT_HISTORY_CONTENT {content_index}>>>\n"
            )

def _load_prompt_history_record(chunk):
    """Load one legacy JSON record or one raw-content history record."""
    chunk = chunk.strip()
    if not chunk:
        return None

    first_content = _PROMPT_HISTORY_CONTENT_HEADER.search(chunk)
    if first_content is None:
        return json.loads(chunk)

    record = json.loads(chunk[: first_content.start()].rstrip())
    content_blocks = {}
    cursor = first_content.start()
    while cursor < len(chunk):
        match = _PROMPT_HISTORY_CONTENT_HEADER.match(chunk, cursor)
        if match is None:
            if chunk[cursor:].strip():
                raise ValueError("Unexpected text in prompt history content blocks.")
            break
        content_index = int(match.group("index"))
        content_length = int(match.group("length"))
        content_start = match.end()
        content_end = content_start + content_length
        if content_end > len(chunk):
            raise ValueError("Prompt history content block is truncated.")
        content = chunk[content_start:content_end]
        end_marker = f"<<<END_PROMPT_HISTORY_CONTENT {content_index}>>>"
        remainder = chunk[content_end:]
        if remainder.startswith("\n"):
            remainder = remainder[1:]
            cursor = content_end + 1
        else:
            cursor = content_end
        if not remainder.startswith(end_marker):
            raise ValueError("Prompt history content block has no closing marker.")
        cursor += len(end_marker)
        if cursor < len(chunk) and chunk[cursor] == "\n":
            cursor += 1
        content_blocks[content_index] = content

    for message in record.get("messages", []):
        if not isinstance(message, dict):
            continue
        for field in _PROMPT_HISTORY_TEXT_FIELDS:
            content = message.get(field)
            if not isinstance(content, dict) or "__prompt_history_content__" not in content:
                continue
            content_index = int(content["__prompt_history_content__"])
            if content_index not in content_blocks:
                raise ValueError("Prompt history references a missing content block.")
            message[field] = content_blocks[content_index]
    return record

def _load_prompt_history(path):
    """Load raw-content history records and previous JSON-based formats."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return []

    with open(path, "r", encoding="utf-8", newline="") as history_file:
        history_text = history_file.read()
    if history_text.startswith("=" * 72 + "\r\n"):
        history_text = history_text.replace("\r\n", "\n")

    try:
        records = json.loads(history_text)
    except json.JSONDecodeError:
        # Migrate delimiter-separated records, including the raw-content
        # format and the original JSON-object format.
        records = []
        separator = "=" * 72 + "\n"
        start = cursor = 0
        boundaries = re.compile(
            re.escape(separator) + "|" + _PROMPT_HISTORY_CONTENT_HEADER.pattern
        )
        while match := boundaries.search(history_text, cursor):
            if match.group("length") is not None:
                cursor = match.end() + int(match.group("length"))
                continue
            record = _load_prompt_history_record(history_text[start:match.start()])
            if record is not None:
                records.append(record)
            start = cursor = match.end()
        record = _load_prompt_history_record(history_text[start:])
        if record is not None:
            records.append(record)

    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list):
        raise ValueError("Prompt history must contain a JSON array of records.")

    migrated_records = []
    for record in records:
        if isinstance(record, dict) and isinstance(record.get("messages"), list):
            record = dict(record)
            record["messages"] = _prompt_history_messages(record["messages"])
        migrated_records.append(record)
    return migrated_records

def _llm_response_history_metadata(data):
    """Preserve host-supplied response metadata without synthesizing reasoning."""
    metadata = {
        key: data[key]
        for key in ("id", "model", "usage", "timings")
        if key in data
    }
    message = data["choices"][0]["message"]
    metadata["reasoning_returned"] = any(
        bool(message.get(field)) for field in _PROMPT_HISTORY_TEXT_FIELDS if field != "content"
    )
    return metadata

def append_prompt_history(messages, path=None, metadata=None):
    """Append a request or response with raw readable content and reasoning."""
    path = PROMPT_HISTORY_FILE if path is None else path
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with PROMPT_HISTORY_LOCK:
        records = _load_prompt_history(path)
        records.append(
            {
                "metadata": {
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    **(metadata or {}),
                },
                "messages": _prompt_history_messages(messages),
            }
        )

        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".prompt_history_",
            suffix=".tmp",
            dir=directory,
            text=True,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as history_file:
                _write_prompt_history_records(history_file, records)
                history_file.flush()
                os.fsync(history_file.fileno())
            os.replace(temporary_path, path)
            # JSONL is a machine-readable mirror, not a runtime input.
            with open(os.path.splitext(path)[0] + ".jsonl", "a", encoding="utf-8") as jsonl:
                jsonl.write(json.dumps(records[-1], ensure_ascii=False) + "\n")
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)

def ask_llm(
    messages,
    max_retries=LLM_CONNECTION_RETRIES,
    retry_delay=5,
    response_format=None,
    history_metadata=None,
    chat_template=None,
    jinja=None,
    parse_json_response=False,
    single_content_attempt=False,
    complete_prompt=True,
):
    """Transport a complete stage prompt without interpreting or repairing its reply."""
    if response_format is not None or parse_json_response is not False or not complete_prompt:
        raise ValueError("Stages must provide complete prompts and parse their own responses.")
    last_error = None
    last_connection_error = None
    received_response = False
    history_purpose = str((history_metadata or {}).get("purpose", ""))
    # Purpose selects one standardized sampling/reasoning profile. Request
    # context and output capacity remain independent per-purpose requirements.
    llm_settings = LLM_PURPOSE_PROFILES.get(
        history_purpose,
        EXTRACTOR_LLM_SETTINGS,
    )

    estimated_input_tokens = estimate_message_tokens(messages)
    effective_context_budget = LLM_PURPOSE_CONTEXT_TOKEN_BUDGETS.get(
        history_purpose,
        LLM_DEFAULT_CONTEXT_TOKEN_BUDGET,
    )
    if effective_context_budget <= LLM_CONTEXT_SAFETY_TOKENS:
        raise ValueError("context_token_budget must leave room for completion.")
    available_completion_tokens = (
        effective_context_budget
        - LLM_CONTEXT_SAFETY_TOKENS
        - estimated_input_tokens
    )
    if available_completion_tokens < LLM_MIN_COMPLETION_TOKENS:
        raise RuntimeError(
            "LLM request exceeds the configured local context budget: "
            f"{estimated_input_tokens} estimated input tokens leave only "
            f"{max(0, available_completion_tokens)} completion tokens inside "
            f"{effective_context_budget}. Simplify the stage prompt."
        )
    effective_max_tokens = min(
        int(available_completion_tokens),
        int(LLM_PURPOSE_MAX_OUTPUT_TOKENS.get(
            history_purpose,
            LLM_DEFAULT_MAX_OUTPUT_TOKENS,
        )),
    )
    temperature = llm_settings["temperature"]
    top_p = llm_settings["top_p"]
    top_k = llm_settings["top_k"]
    min_p = llm_settings["min_p"]
    presence_penalty = llm_settings["presence_penalty"]
    frequency_penalty = llm_settings["frequency_penalty"]
    repeat_penalty = llm_settings["repeat_penalty"]
    configured_seed = llm_settings.get("seed")
    seed = generate_random_llm_seed() if configured_seed is None else configured_seed
    thinking_budget_tokens = llm_settings["thinking_budget_tokens"]
    reasoning_budget_message = llm_settings["reasoning_budget_message"]
    enable_thinking = llm_settings["enable_thinking"]
    attempt = 0
    max_attempts = max(1, int(max_retries))
    while attempt < max_attempts:
        attempt += 1
        try:
            llm_seed = seed if seed is not None else generate_random_llm_seed()
            request_payload = {
                "messages": messages,
                "temperature": temperature,
                "max_tokens": effective_max_tokens,
                "seed": llm_seed,
            }
            optional_sampling_parameters = {
                "top_p": top_p,
                "top_k": top_k,
                "min_p": min_p,
                "presence_penalty": presence_penalty,
                "frequency_penalty": frequency_penalty,
                "repeat_penalty": repeat_penalty,
            }
            request_payload.update(
                {
                    name: value
                    for name, value in optional_sampling_parameters.items()
                    if value is not None
                }
            )
            chat_template_kwargs = {}

            if enable_thinking is not None:
                chat_template_kwargs["enable_thinking"] = bool(enable_thinking)
            if chat_template_kwargs:
                request_payload["chat_template_kwargs"] = chat_template_kwargs
            if thinking_budget_tokens is not None:
                request_payload["thinking_budget_tokens"] = int(
                    thinking_budget_tokens
                )
            if reasoning_budget_message is not None:
                request_payload["reasoning_budget_message"] = str(
                    reasoning_budget_message
                )
            sampling_metadata = {
                name: request_payload[name]
                for name in (
                    "temperature",
                    "top_p",
                    "top_k",
                    "min_p",
                    "presence_penalty",
                    "frequency_penalty",
                    "repeat_penalty",
                    "thinking_budget_tokens",
                    "reasoning_budget_message",
                )
                if name in request_payload
            }
            # response_format is a local schema contract only: the system
            # prompt carries it and Python parses/validates the reply. Never
            # request host-side constrained decoding or a schema fallback.
            append_prompt_history(
                messages,
                metadata={
                    "response_format": False,
                    **(history_metadata or {}),
                    "seed": llm_seed,
                    "sampling_parameters": sampling_metadata,
                    "entry_type": "request",
                    "transport_attempt": attempt,
                },
            )
            request_label = history_purpose or "unclassified"
            llm_wait_started_at = time.monotonic()
            console_log(
                f"LLM request started: {request_label} "
                f"(attempt {attempt}/{max_attempts}, "
                f"~{estimated_input_tokens} input tokens, "
                f"{thinking_budget_tokens} thinking tokens).",
                flush=True,
            )
            runtime = ACTIVE_PIPELINE_RUNTIME
            post = runtime.post if runtime is not None else requests.post
            response = post(
                f"{LLM_HOST_URL}/v1/chat/completions",
                json=request_payload,
                timeout=600
            )
            raise_for_llm_host_status(response)
            data = response.json()
            received_response = True
            choice = data["choices"][0]
            finish_reason = str(choice.get("finish_reason") or "").strip().lower()
            console_log(
                f"LLM request finished: {request_label} "
                f"({time.monotonic() - llm_wait_started_at:.1f}s"
                + (f", finish_reason={finish_reason}" if finish_reason else "")
                + ").",
                flush=True,
            )
            response_metadata = {
                "response_format": False,
                **(history_metadata or {}),
                "seed": llm_seed,
                "sampling_parameters": sampling_metadata,
                "finish_reason": finish_reason or None,
                "entry_type": "response",
                "transport_attempt": attempt,
                **_llm_response_history_metadata(data),
            }
            append_prompt_history(
                [{"role": "assistant", **choice["message"]}],
                metadata=response_metadata,
            )
            content = choice["message"]["content"]
            if finish_reason in {"length", "max_tokens"}:
                raise ValueError(
                    "LLM host truncated the response at the configured "
                    f"max_tokens={effective_max_tokens} before completion."
                )
            if not isinstance(content, str):
                raise ValueError("LLM host returned unsupported message content.")
            return content
        except requests.RequestException as e:
            last_error = e
            if isinstance(e, (requests.ConnectionError, requests.Timeout)):
                last_connection_error = e
            console_log(
                f"LLM request failed (attempt {attempt}/{max_attempts}): {e}"
            )
            if attempt < max_attempts:
                time.sleep(retry_delay)
        except (
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            json.JSONDecodeError
        ) as e:
            last_error = e
            console_log(
                f"LLM response/content was unusable (attempt "
                f"{attempt}/{max_attempts}); {'stopping' if complete_prompt else 'retrying'}: {e}"
            )
            if single_content_attempt and received_response:
                break
            if attempt < max_attempts:
                time.sleep(retry_delay)

    if last_connection_error is not None and not received_response:
        raise LLMConnectionError(
            f"LLM host could not be reached after {max_attempts} attempts. "
            f"Last error: {last_connection_error}"
        ) from last_connection_error

    raise RuntimeError(f"LLM request failed: {last_error}") from last_error

def estimate_text_tokens(text):
    if not text:
        return 0
    return math.ceil(len(text) / CHARS_PER_TOKEN_ESTIMATE)

def estimate_message_tokens(messages):
    # Extract text from one message content value.
    def content_text(content):
        if isinstance(content, list):
            return "\n".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        return str(content or "")

    return sum(
        estimate_text_tokens(content_text(message.get("content", ""))) + 12
        for message in messages
    )

def parse_story_beat_instructions(story):
    story = str(story or "")
    matches = list(_BEAT_INSTRUCTIONS.finditer(story))
    if len(matches) > 1:
        raise ValueError("story.txt contains more than one beat_instructions directive.")
    if not matches:
        return story.strip(), ""
    match = matches[0]
    narrative = (story[:match.start()] + story[match.end():]).strip()
    return narrative, match.group("instructions")

def _normalize_instruction_check_text(text):
    return re.sub(r"[*_`]", "", " ".join(str(text or "").split())).casefold()

def validate_generated_beat_instructions(beats, beat_instructions):
    """Validate common explicit, mechanically checkable beat constraints."""
    instructions = str(beat_instructions or "")
    if not instructions.strip():
        return []

    normalized_beats = [
        _normalize_instruction_check_text(beat)
        for beat in beats
    ]
    combined = "\n".join(normalized_beats)
    issues = []
    quote = r'["\u201c](?P<phrase>.*?)["\u201d]'
    placement_patterns = (
        re.compile(
            rf"(?is)in\s+beat\s+(?P<beat>\d+)[^.\n]{{0,240}}?"
            rf"exact\s+phrase\s+{quote}"
        ),
        re.compile(
            rf"(?is)exact\s+phrase\s+{quote}[^.\n]{{0,240}}?"
            rf"in\s+beat\s+(?P<beat>\d+)"
        ),
    )
    placed_phrases = set()
    for pattern in placement_patterns:
        for match in pattern.finditer(instructions):
            phrase = match.group("phrase")
            target = int(match.group("beat"))
            key = _normalize_instruction_check_text(phrase)
            if (key, target) in placed_phrases:
                continue
            placed_phrases.add((key, target))
            if not 1 <= target <= len(normalized_beats):
                issues.append(
                    f"Instruction targets beat {target}, but only "
                    f"{len(normalized_beats)} beats exist."
                )
                continue
            counts = [beat.count(key) for beat in normalized_beats]
            if counts[target - 1] != 1 or sum(counts) != 1:
                issues.append(
                    f"Exact phrase {phrase!r} must appear once in beat "
                    f"{target} and nowhere else."
                )

    all_exact_phrases = re.findall(
        r'(?is)exact\s+phrase\s+["\u201c](.*?)["\u201d]',
        instructions,
    )
    placed_keys = {key for key, _ in placed_phrases}
    for phrase in all_exact_phrases:
        key = _normalize_instruction_check_text(phrase)
        if key not in placed_keys and key not in combined:
            issues.append(f"Required exact phrase {phrase!r} is missing.")

    for banned in re.findall(
        r'(?is)do\s+not\s+use\s+the\s+word\s+["\u201c](.*?)["\u201d]',
        instructions,
    ):
        key = _normalize_instruction_check_text(banned)
        if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", combined):
            issues.append(f"Prohibited word {banned!r} appears in the beats.")

    ending_match = re.search(
        r'(?is)(?:entire\s+story|final\s+beat)\s+must\s+end\s+with\s+'
        r'(?:the\s+)?exact\s+sentence\s+["\u201c](.*?)["\u201d]',
        instructions,
    )
    if ending_match:
        ending = ending_match.group(1)
        if not normalized_beats[-1].endswith(
            _normalize_instruction_check_text(ending)
        ):
            issues.append(
                f"Final beat must end with exact sentence {ending!r}."
            )
    return list(dict.fromkeys(issues))

def validate_generated_beat_exclusions(beats, phrase_exclusions, beat_start=1):
    """Report excluded whole words or phrases found in beat text."""
    if (
        isinstance(beat_start, bool)
        or not isinstance(beat_start, int)
        or beat_start <= 0
    ):
        raise ValueError("Beat exclusion validation requires a positive beat_start.")

    exclusions = []
    seen = set()
    for raw_exclusion in phrase_exclusions or []:
        exclusion = " ".join(str(raw_exclusion).split()).strip()
        key = exclusion.casefold()
        if not exclusion or key in seen:
            continue
        exclusions.append((exclusion, key))
        seen.add(key)

    issues = []
    for offset, raw_beat in enumerate(beats or []):
        beat = " ".join(str(raw_beat).split()).casefold()
        for exclusion, key in exclusions:
            parts = key.split(" ")
            expression = r"\s+".join(re.escape(part) for part in parts)
            if key[0].isalnum() or key[0] == "_":
                expression = r"(?<!\w)" + expression
            if key[-1].isalnum() or key[-1] == "_":
                expression += r"(?!\w)"
            if re.search(expression, beat):
                issues.append(
                    f"Beat {beat_start + offset} contains prohibited word or "
                    f"phrase {exclusion!r}."
                )
    return issues

def _wardrobe_component_field(value):
    """Return the structured slot named by an explicit garment phrase."""
    text = str(value or "")
    matches = [
        field for field, pattern in _WARDROBE_COMPONENT_PATTERNS.items()
        if pattern.search(text)
    ]
    return matches[0] if len(matches) == 1 else None

def _split_wardrobe_components(value):
    """Split a plainly enumerated outfit into independently classifiable parts."""
    text = str(value or "").strip(" ,;:-")
    if not text:
        return []
    text = _WARDROBE_ACTION_BOUNDARY_RE.sub("", text).strip(" ,;:-")
    raw_parts = re.split(
        r"\s*(?:;|,|\s+(?:and|plus)\s+)\s*",
        text,
        flags=re.IGNORECASE,
    )
    parts = []
    for raw_part in raw_parts:
        part = re.sub(r"(?i)^(?:and\s+)?(?:a|an|the)\s+", "", raw_part)
        part = part.strip(" ,;:-")
        field = _wardrobe_component_field(part)
        if part and field:
            parts.append((field, part))
    return parts

def _join_wardrobe_components(values):
    values = list(dict.fromkeys(value for value in values if value))
    return _english_join(values) if values else "N/A"

def _explicit_wardrobe_from_description(description, subject_name):
    """Extract only plainly stated, subject-scoped wardrobe enumerations."""
    text = str(description or "")
    name = str(subject_name or "").strip()
    if not name or not re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", text):
        return {}
    context = _subject_description_context(text, name)
    extracted = {}
    for match in _WARDROBE_DESCRIPTION_RE.finditer(context):
        for field, component in _split_wardrobe_components(match.group("items")):
            extracted.setdefault(field, []).append(component)
    return {
        field: _join_wardrobe_components(values)
        for field, values in extracted.items()
    }

def _subject_description_context(newest_description, subject_name=None):
    """Limit removal evidence to sentences about the affected Subject."""
    text = str(newest_description or "")
    name = str(subject_name or "").strip()
    if not text.strip() or not name:
        return text
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text)
        if sentence.strip()
    ]
    matching = []
    for sentence in sentences:
        if re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", sentence):
            # Prefer clause-level context when a sentence contains multiple
            # subjects. Split on commas, semicolons, and coordinating
            # conjunctions and return only clauses that mention the name.
            clauses = [c.strip() for c in re.split(r"[,;:\n]+|\b(?:and|but|while|when)\b", sentence) if c.strip()]
            clause_matches_idx = [i for i, c in enumerate(clauses) if re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", c)]
            clause_matches = [clauses[i] for i in clause_matches_idx]
            # Include the complete run of descriptive clauses that follows a
            # named subject until another proper name starts a new subject
            # clause.  The old one-clause lookahead truncated enumerated
            # outfits such as "wearing a tight, black tank top and denim
            # jeans" to just "wearing a tight" before wardrobe extraction saw
            # it.  Do not borrow a second subject's facts from the same
            # sentence.
            for i in clause_matches_idx:
                # A name at the end of a clause is often an object ("beside
                # Leo"), not the owner of the preceding clauses.  Starting at
                # the matching clause avoids assigning Maya's outfit to Leo.
                start = i
                end = i + 1
                while end < len(clauses):
                    nxt = clauses[end]
                    if re.search(r"\b[A-Z][a-z]{1,}\b", nxt):
                        break
                    end += 1
                clause_matches.extend(
                    clauses[index]
                    for index in range(start, end)
                    if clauses[index] not in clause_matches
                )
            if clause_matches:
                matching.extend(clause_matches)
            else:
                matching.append(sentence)
    # Preserve clause boundaries: wardrobe extraction uses commas and
    # conjunctions to split an enumerated outfit into canonical slots.
    return ", ".join(matching) if matching else text

def _replace_excluded_picture_tags_for_h3(
    value,
    conditioning_mode,
    excluded_picture_ids=None,
):
    """Redirect incompatible continuation Picture tags to video continuity."""
    text = str(value or "")
    excluded = {
        int(item)
        for item in (excluded_picture_ids or ())
        if isinstance(item, int) or str(item).isdigit()
    }
    if conditioning_mode != "continuation" or not excluded or not text:
        return text

    pattern = re.compile(
        r"(?i)<Picture\s+(%s)>" % "|".join(
            str(number) for number in sorted(excluded)
        )
    )
    return pattern.sub("the supplied opening guide", text)

def _remap_append_picture_tags_for_h3(value, picture_slot_map=None):
    """Remap canonical Picture tags to dense append batch slots in H3 text only."""

    text = str(value or "")
    packed_slots = {
        int(canonical_id): int(packed_slot)
        for canonical_id, packed_slot in (picture_slot_map or {}).items()
        if (isinstance(canonical_id, int) or str(canonical_id).isdigit())
        and (isinstance(packed_slot, int) or str(packed_slot).isdigit())
    }

    # Replace each matched value with its canonical form.
    def replace(match):
        canonical_id = int(match.group("picture"))
        packed_slot = packed_slots.get(canonical_id)
        return (
            f"<Picture {packed_slot}>"
            if packed_slot is not None
            else match.group(0)
        )

    return re.sub(
        r"(?i)<Picture\s+(?P<picture>\d+)>",
        replace,
        text,
    )

def _condition_append_prompt_for_h3(
    h3_prompt,
    excluded_picture_ids,
    picture_slot_map,
    protected_picture_ids=None,
):
    """Apply append-only Picture exclusion and packing at the H3 boundary."""

    protected = {
        int(value)
        for value in (protected_picture_ids or ())
        if isinstance(value, int) or str(value).isdigit()
    }
    excluded = {
        int(value)
        for value in (excluded_picture_ids or ())
        if (isinstance(value, int) or str(value).isdigit())
        and int(value) not in protected
    }
    remap = {
        int(canonical_id): int(packed_slot)
        for canonical_id, packed_slot in (picture_slot_map or {}).items()
        if (isinstance(canonical_id, int) or str(canonical_id).isdigit())
        and (isinstance(packed_slot, int) or str(packed_slot).isdigit())
        and int(canonical_id) not in protected
    }
    conditioned = _replace_excluded_picture_tags_for_h3(
        h3_prompt,
        "continuation",
        excluded,
    )
    return _remap_append_picture_tags_for_h3(
        conditioned,
        remap,
    )

def normalize_visual_style(value):
    style = " ".join(str(value or "").split()).strip(" ,.;:")
    return style or DEFAULT_VISUAL_STYLE

class WorkflowConfigurationError(RuntimeError):
    """A local ComfyUI workflow does not match the supported runtime contract."""

class ComfyUIExecutionError(RuntimeError):
    """A completed ComfyUI prompt failed during node execution."""

class ComfyUIRenderTimeout(RuntimeError):
    """A ComfyUI prompt remained pending past its render deadline."""

class ComfyUIConnectionError(RuntimeError):
    """ComfyUI remained unreachable after the connection budget."""

def _is_guid_connection_error(error):
    text = str(error).lower()
    if not any(token in text for token in ("guid", "client_id", "client id")):
        return False
    return any(token in text for token in (
        "connect",
        "connection",
        "unable",
        "failed",
        "refused",
    ))

def queue_workflow(
    workflow,
    max_retries=COMFY_QUEUE_RETRIES,
    retry_delay=COMFY_QUEUE_RETRY_DELAY
):
    last_error = None
    last_connection_error = None
    received_response = False
    client_id = str(uuid.uuid4())
    guid_attempts = 0

    for attempt in range(1, max_retries + 1):
        try:
            response = requests.post(
                f"{COMFY_URL}/prompt",
                json={"prompt": workflow, "client_id": client_id},
                timeout=60
            )
            received_response = True
            if 400 <= response.status_code < 500:
                raise RuntimeError(
                    f"ComfyUI rejected workflow with HTTP "
                    f"{response.status_code}:\n{response.text}"
                )
            response.raise_for_status()
            data = response.json()
            return data["prompt_id"]
        except RuntimeError as e:
            error_text = str(e)
            if "MiniMaxH3AddGuide" in error_text and any(
                token in error_text.lower()
                for token in ("unknown", "not found", "does not exist", "not registered")
            ):
                raise WorkflowConfigurationError(
                    "ComfyUI core is missing native 'Add Guide for MiniMax H3' "
                    "(MiniMaxH3AddGuide). Update ComfyUI; no custom node is required."
                ) from e
            # A rejected prompt is still a recoverable queue attempt. Retry
            # it through the same bounded ComfyUI budget so transient server
            # validation/state races do not abort the whole run immediately.
            last_error = e
            console_log(
                f"ComfyUI queue rejected the workflow "
                f"(attempt {attempt}/{max_retries}): {e}"
            )
            if attempt < max_retries:
                time.sleep(retry_delay)
        except (
            requests.RequestException,
            KeyError,
            TypeError,
            ValueError
        ) as e:
            last_error = e
            if isinstance(e, (requests.ConnectionError, requests.Timeout)):
                last_connection_error = e
            if _is_guid_connection_error(e):
                guid_attempts += 1
                if guid_attempts >= 3:
                    previous_client_id = client_id
                    client_id = str(uuid.uuid4())
                    console_log(
                        f"ComfyUI connection failed for GUID "
                        f"{previous_client_id}; re-submitting prompt "
                        f"with a new client ID {client_id}."
                    )
                    guid_attempts = 0
                else:
                    console_log(
                        f"ComfyUI queue failed for GUID {client_id} "
                        f"({guid_attempts}/3): {e}"
                    )
            else:
                console_log(
                    f"ComfyUI queue failed (attempt {attempt}/{max_retries}): {e}"
                )
            if attempt < max_retries:
                time.sleep(retry_delay)

    if last_connection_error is not None and not received_response:
        raise ComfyUIConnectionError(
            f"ComfyUI could not be reached after {max_retries} attempts."
        ) from last_connection_error
    raise ComfyUIExecutionError(
        f"ComfyUI could not queue the workflow after {max_retries} attempts: "
        f"{last_error}"
    ) from last_error

def wait_for_completion(
    prompt_id,
    max_consecutive_errors=COMFY_HISTORY_MAX_ERRORS,
    retry_delay=COMFY_HISTORY_RETRY_DELAY,
    timeout=COMFY_RENDER_TIMEOUT,
    clock=time.monotonic,
):
    consecutive_errors = 0
    last_connection_error = None
    deadline = clock() + timeout if timeout is not None else None
    render_wait_started_at = time.monotonic()
    next_progress_log_at = render_wait_started_at + 15.0
    console_log(
        f"Waiting for ComfyUI prompt {prompt_id} to finish rendering.",
        flush=True,
    )

    while True:
        if deadline is not None and clock() >= deadline:
            raise ComfyUIRenderTimeout(
                f"ComfyUI prompt {prompt_id} remained pending for "
                f"{timeout:g} seconds."
            )
        try:
            response = requests.get(
                f"{COMFY_URL}/history/{prompt_id}",
                timeout=60
            )
            response.raise_for_status()
            history = response.json()
            consecutive_errors = 0

            if prompt_id in history:
                result = history[prompt_id]
                status = result.get("status", {})
                if status.get("completed"):
                    if status.get("status_str") != "success":
                        details = []
                        for message in status.get("messages", []):
                            if not isinstance(message, list) or len(message) < 2:
                                continue
                            if message[0] != "execution_error":
                                continue
                            payload = message[1]
                            if not isinstance(payload, dict):
                                continue
                            details.append(
                                "node={node}, type={exception_type}, "
                                "message={exception_message}, traceback={traceback}"
                                .format(
                                    node=payload.get("node_id", "unknown"),
                                    exception_type=payload.get(
                                        "exception_type", "unknown"
                                    ),
                                    exception_message=payload.get(
                                        "exception_message", "unknown"
                                    ),
                                    traceback=payload.get("traceback", "unknown"),
                                )
                            )
                        detail_text = "\n".join(details) or json.dumps(
                            status, indent=2
                        )
                        raise ComfyUIExecutionError(
                            "ComfyUI execution failed:\n" + detail_text
                        )
                    console_log(
                        f"ComfyUI prompt {prompt_id} finished after "
                        f"{time.monotonic() - render_wait_started_at:.1f}s.",
                        flush=True,
                    )
                    return result

            wall_now = time.monotonic()
            if wall_now >= next_progress_log_at:
                console_log(
                    f"Still waiting for ComfyUI prompt {prompt_id} "
                    f"({wall_now - render_wait_started_at:.0f}s elapsed).",
                    flush=True,
                )
                next_progress_log_at = wall_now + 15.0

            sleep_time = 2
            if deadline is not None:
                sleep_time = min(sleep_time, max(0, deadline - clock()))
            time.sleep(sleep_time)
        except (ComfyUIExecutionError, ComfyUIRenderTimeout):
            raise
        except (
            requests.RequestException,
            TypeError,
            ValueError
        ) as e:
            consecutive_errors += 1
            if isinstance(e, (requests.ConnectionError, requests.Timeout)):
                last_connection_error = e
            console_log(
                f"ComfyUI history check failed "
                f"({consecutive_errors}/{max_consecutive_errors}): {e}"
            )
            if consecutive_errors >= max_consecutive_errors:
                if last_connection_error is not None:
                    raise ComfyUIConnectionError(
                        f"Lost communication with ComfyUI after "
                        f"{max_consecutive_errors} attempts."
                    ) from last_connection_error
                raise ComfyUIExecutionError(
                    f"ComfyUI returned unusable history after "
                    f"{max_consecutive_errors} attempts: {e}"
                ) from e
            time.sleep(retry_delay)

def get_video_path(result, workflow):
    save_node_id, _ = find_workflow_node(
        workflow,
        SAVE_VIDEO_NODE_NAME,
        "queued workflow",
        "SaveVideo"
    )
    try:
        video = result["outputs"][save_node_id]["images"][0]
        filename = video["filename"]
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(
            "Could not locate the Save Video output in ComfyUI history."
        ) from e

    subfolder = video.get("subfolder", "")
    path = os.path.abspath(os.path.join(COMFY_OUTPUT, subfolder, filename))
    if not os.path.exists(path):
        raise FileNotFoundError(f"Generated video not found: {path}")
    return path

def get_video_resolution(video_path):
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "json",
            video_path
        ],
        capture_output=True,
        text=True,
        check=True
    )
    data = json.loads(result.stdout)
    stream = data["streams"][0]
    return int(stream["width"]), int(stream["height"])

def extract_video_frame(
    video_path,
    frame_name,
    *,
    input_directory=None,
    final_frame=False,
    frame_index=None,
    temporary_prefix=".minimax_frame_",
    error_label="video frame",
):
    """Atomically extract one exact decoded frame into ComfyUI's input folder."""

    if bool(final_frame) == (frame_index is not None):
        raise ValueError("Choose exactly one of final_frame or frame_index.")
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(
            f"Cannot extract {error_label}: source video is missing: {video_path!r}"
        )
    if not isinstance(frame_name, str) or not frame_name.strip():
        raise ValueError("A destination frame filename is required.")
    if frame_index is not None:
        if (
            not isinstance(frame_index, int)
            or isinstance(frame_index, bool)
            or frame_index < 0
        ):
            raise ValueError("frame_index must be a non-negative integer.")

    input_directory = os.path.abspath(input_directory or COMFY_INPUT)
    os.makedirs(input_directory, exist_ok=True)
    frame_name = frame_name.strip()
    frame_path = os.path.join(input_directory, frame_name)
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=temporary_prefix,
        suffix=".png",
        dir=input_directory,
    )
    os.close(descriptor)
    command = [
        "ffmpeg",
        "-y",
        "-i",
        video_path,
        "-map",
        "0:v:0",
    ]
    if final_frame:
        command.extend(["-vf", "reverse"])
    else:
        command.extend(["-vf", f"select=eq(n\\,{frame_index})", "-vsync", "0"])
    command.extend([
        "-frames:v",
        "1",
        "-update",
        "1",
        "-an",
        temporary_path,
    ])
    try:
        subprocess.run(command, check=True)
        if not os.path.isfile(temporary_path) or os.path.getsize(temporary_path) == 0:
            raise RuntimeError(f"ffmpeg did not produce {error_label}.")
        os.replace(temporary_path, frame_path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)
    if not os.path.isfile(frame_path) or os.path.getsize(frame_path) == 0:
        raise RuntimeError(f"Extracted {error_label} is missing or empty: {frame_path}")
    return frame_name

def get_video_frame_count(video_path):
    """Return the decoded video-frame count using ffprobe."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(
            f"Cannot count frames: source video is missing: {video_path!r}"
        )
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-count_frames",
            "-select_streams", "v:0",
            "-show_entries", "stream=nb_read_frames,nb_frames",
            "-of", "json",
            video_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(result.stdout)
    streams = data.get("streams") or []
    if not streams:
        raise RuntimeError(f"ffprobe found no video stream in {video_path!r}.")
    stream = streams[0]
    for field in ("nb_read_frames", "nb_frames"):
        value = str(stream.get(field) or "").strip()
        if value.isdigit() and int(value) > 0:
            return int(value)
    raise RuntimeError(f"ffprobe could not determine frame count for {video_path!r}.")

def normalize_character_reference_images(value):
    """Return canonical generated Picture metadata keyed by character name."""
    if not isinstance(value, dict):
        return {}
    normalized = {}
    for raw_name, raw_record in value.items():
        if not isinstance(raw_record, dict):
            continue
        name = " ".join(str(raw_name or raw_record.get("name") or "").split()).strip()
        try:
            picture_number = int(raw_record.get("picture_number"))
        except (TypeError, ValueError):
            continue
        image_path = str(raw_record.get("image_path") or "").strip()
        image_name = str(raw_record.get("image_name") or "").strip()
        if image_path:
            image_path = os.path.abspath(os.path.expanduser(image_path))
            if not image_name:
                image_name = os.path.basename(image_path)
        elif image_name:
            # Backward compatibility for checkpoints produced before state
            # media moved out of ComfyUI/input.
            legacy_path = os.path.join(COMFY_INPUT, image_name)
            if os.path.isfile(legacy_path):
                image_path = os.path.abspath(legacy_path)
        signature = str(raw_record.get("signature") or "").strip()
        try:
            version = max(1, int(raw_record.get("version") or 1))
        except (TypeError, ValueError):
            version = 1
        if not name or picture_number <= 0 or not image_name:
            continue
        description = " ".join(
            str(raw_record.get("description") or "").split()
        )
        raw_wardrobe = raw_record.get("wardrobe")
        if not isinstance(raw_wardrobe, dict):
            raw_wardrobe = {}
        wardrobe = {
            field: str(raw_wardrobe.get(field) or "").strip()
            for field in _WARDROBE_FIELDS
            if str(raw_wardrobe.get(field) or "").strip()
        }
        if not wardrobe and description:
            wardrobe = _explicit_wardrobe_from_description(description, name)
        authority = str(raw_record.get("authority") or "").strip().casefold()
        if authority not in {"clothing_only", "identity_and_clothing"}:
            authority = ""
        normalized[name] = {
            "name": name,
            "picture_number": picture_number,
            "image_name": image_name,
            "image_path": image_path,
            "signature": signature,
            "version": version,
            "description": description,
            "wardrobe": wardrobe,
            "clothing_condition": " ".join(
                str(raw_record.get("clothing_condition") or "").split()
            ),
            "authority": authority,
        }
    return normalized

def build_character_reference_h3_prompt(
    character_description,
    *,
    has_identity_reference=True,
    visual_style=DEFAULT_VISUAL_STYLE,
):
    """Build a one-second front-facing character/current-appearance reference prompt."""
    description = " ".join(str(character_description or "").split()).strip(" .")
    if not description:
        raise ValueError("Character reference requires a character description.")
    visual_style = normalize_visual_style(visual_style)
    identity_clause = (
        "<Picture 1> references only the identity and physical appearance of this "
        "character; preserve that same face/head, hair, age, build, species, body, "
        "and distinguishing traits. Do not copy clothing from <Picture 1>; the "
        "clothing described in text is authoritative for this reference render. "
        if has_identity_reference
        else (
            "No prior identity Picture is supplied. The text description is authoritative "
            "for this character's identity and current physical appearance; establish one "
            "stable face/head, hair, age, build, species, body, and distinguishing traits "
            "that this generated Picture will own for later segments. "
        )
    )
    return (
        f"detailed_description: [Shot 1] {visual_style}. "
        "A single subject is centered and "
        "front-facing in a neutral natural full-body pose, with the complete current physical "
        "appearance clearly visible. Use one continuous static shot for exactly 1 second. "
        + identity_clause
        + f"{description}. Keep the face/head, body/anatomy, species traits, and "
        "distinguishing features clear and unobstructed. For a nonhuman creature, keep "
        "external anatomy species-appropriate and do not invent human sex-specific anatomy "
        "unless the description explicitly establishes it. Clothing in the supplied "
        "description is authoritative. FIXED CLOTHING RULE: any subject described as "
        "humanoid must wear clothes regardless of species. "
        "If such a humanoid has no clothing specified in text, render simple "
        "setting-appropriate clothing. Otherwise do not add, remove, substitute, or "
        "redesign garments, footwear, or accessories; for a non-humanoid whose text "
        "specifies no clothing, do not invent clothing. Use a plain unobtrusive background. Do not orbit, "
        "pan, zoom, cut, add another character, or invent story action.\n\n"
        "overall_soundscape: N/A\n"
        "non_diegetic_music: N/A\n"
    )

def stage_character_reference_image(reference_record):
    """Stage one authoritative state PNG into ComfyUI/input for LoadImage."""
    if not isinstance(reference_record, dict):
        raise ValueError("Character reference metadata must be an object.")
    image_path = str(reference_record.get("image_path") or "").strip()
    image_name = str(reference_record.get("image_name") or "").strip()
    if not image_path:
        # Legacy checkpoints may still point directly at an input image.
        legacy_path = os.path.join(COMFY_INPUT, image_name)
        if os.path.isfile(legacy_path):
            return image_name
        raise FileNotFoundError(
            f"Character reference state image is missing a persistent path: "
            f"{image_name!r}"
        )
    image_path = os.path.abspath(os.path.expanduser(image_path))
    if not os.path.isfile(image_path) or os.path.getsize(image_path) == 0:
        raise FileNotFoundError(
            f"Character reference state image is missing or empty: {image_path}"
        )
    os.makedirs(COMFY_INPUT, exist_ok=True)
    staged_name = image_name or os.path.basename(image_path)
    staged_path = os.path.join(COMFY_INPUT, staged_name)
    if os.path.abspath(staged_path) != image_path:
        shutil.copy2(image_path, staged_path)
    return staged_name

def _ensure_character_reference_load_image(
    workflow,
    workflow_label,
    picture_number,
    image_name,
):
    """Reuse template LoadImage nodes through Picture 6, then create more."""
    picture_number = int(picture_number)
    if picture_number <= len(REFERENCE_IMAGE_NODE_NAMES):
        node_name = REFERENCE_IMAGE_NODE_NAMES[picture_number - 1]
        node_id, node = find_workflow_node(
            workflow,
            node_name,
            workflow_label,
            "LoadImage",
        )
    else:
        node_name = f"Generated Reference Image {picture_number}"
        matches = [
            (str(node_id), node)
            for node_id, node in workflow.items()
            if isinstance(node, dict)
            and node.get("class_type") == "LoadImage"
            and node.get("_meta", {}).get("title") == node_name
        ]
        if len(matches) > 1:
            raise WorkflowConfigurationError(
                f"{workflow_label} contains multiple nodes named {node_name!r}."
            )
        if matches:
            node_id, node = matches[0]
        else:
            node_id = _next_workflow_node_id(workflow)
            node = {
                "inputs": {"image": ""},
                "class_type": "LoadImage",
                "_meta": {"title": node_name},
            }
            workflow[node_id] = node
    node.setdefault("inputs", {})["image"] = str(image_name)
    return str(node_id), node

def attach_character_reference_images(
    workflow,
    workflow_label,
    workflow_kind,
    character_references,
):
    """Attach generated Pictures in dense positional order, with no six-slot cap."""
    records = normalize_character_reference_images(character_references)
    if not records:
        return {}
    ordered = sorted(
        records.values(),
        key=lambda item: int(item["picture_number"]),
    )
    attached = {}
    if workflow_kind in {"initial", "append"}:
        _name, destination, _input_names = _reference_destination(
            workflow,
            workflow_label,
            "initial",
        )
        for record in ordered:
            picture_number = int(record["picture_number"])
            staged_name = stage_character_reference_image(record)
            node_id, _node = _ensure_character_reference_load_image(
                workflow,
                workflow_label,
                picture_number,
                staged_name,
            )
            input_name = f"ref_images.ref_image_{picture_number - 1}"
            container, leaf_name = _reference_input_container(
                destination,
                input_name,
            )
            container[leaf_name] = [node_id, 0]
            attached[picture_number] = node_id
        return attached

    raise ValueError(f"Unknown workflow kind: {workflow_kind!r}")

def subject_identity_reference_image(subject_record):
    """Return the configured source Picture image for one character identity."""
    if not isinstance(subject_record, dict):
        return ""
    picture_id = subject_record.get("picture_id")
    try:
        picture_id = int(picture_id)
    except (TypeError, ValueError):
        return ""
    if picture_id <= 0 or picture_id > len(REFERENCE_IMAGE_NODE_NAMES):
        return ""

    workflow = load_workflow(INITIAL_WORKFLOW_FILE)
    label = f"identity source workflow '{INITIAL_WORKFLOW_FILE}'"
    node_name = REFERENCE_IMAGE_NODE_NAMES[picture_id - 1]
    _node_id, image_node = find_workflow_node(
        workflow,
        node_name,
        label,
        "LoadImage",
    )
    image_name = str(image_node.get("inputs", {}).get("image") or "").strip()
    if not image_name or _is_reference_placeholder(image_name):
        return ""
    image_path, decode_error = _validate_comfy_input_image(
        image_name,
        COMFY_INPUT,
    )
    if decode_error is not None:
        raise FileNotFoundError(
            f"Identity reference <Picture {picture_id}> for "
            f"{subject_record.get('name')!r} is invalid ({decode_error}): "
            f"{image_path}"
        )
    return image_name

def character_reference_resolution(
    megapixels,
    *,
    aspect_width=CHARACTER_REFERENCE_ASPECT_WIDTH,
    aspect_height=CHARACTER_REFERENCE_ASPECT_HEIGHT,
    scale_multiple=CHARACTER_REFERENCE_RATIO_SCALE_MULTIPLE,
):
    """Return an exact-ratio portrait resolution for person/outfit references."""
    megapixels = float(megapixels)
    if not math.isfinite(megapixels) or megapixels <= 0:
        raise ValueError("Character-reference megapixels must be positive and finite.")
    aspect_width = int(aspect_width)
    aspect_height = int(aspect_height)
    scale_multiple = int(scale_multiple)
    if aspect_width <= 0 or aspect_height <= 0 or scale_multiple <= 0:
        raise ValueError(
            "Character-reference aspect terms and scale multiple must be positive."
        )
    total_pixels = megapixels * 1024 * 1024
    ideal_scale = math.sqrt(total_pixels / (aspect_width * aspect_height))
    scale = max(
        scale_multiple,
        round(ideal_scale / scale_multiple) * scale_multiple,
    )
    return int(aspect_width * scale), int(aspect_height * scale)

def prepare_character_reference_workflow(
    character_description,
    megapixels,
    steps=6,
    loras=None,
    noise_seed=None,
    picture_number=None,
    identity_image_name="",
    visual_style=DEFAULT_VISUAL_STYLE,
):
    """Prepare the isolated one-second character/clothing reference render."""
    workflow = load_workflow(INITIAL_WORKFLOW_FILE)
    label = f"character reference workflow '{INITIAL_WORKFLOW_FILE}'"
    validate_workflow(workflow, label, is_append=False)
    _, conditioning = find_workflow_node(
        workflow,
        INITIAL_REFERENCE_CONDITIONING_NODE_NAME,
        label,
        "MiniMaxH3ReferenceToVideo",
    )
    inputs = conditioning.setdefault("inputs", {})
    for key in list(inputs):
        if (
            str(key).startswith("ref_images.")
            or str(key).startswith("ref_videos.")
            or str(key).startswith("ref_video_audios.")
        ):
            inputs.pop(key, None)
    inputs.pop("ref_images", None)
    inputs.pop("ref_videos", None)
    inputs.pop("ref_video_audios", None)

    identity_image_name = str(identity_image_name or "").strip()
    if identity_image_name:
        identity_node_id, identity_node = find_workflow_node(
            workflow,
            REFERENCE_IMAGE_NODE_NAMES[0],
            label,
            "LoadImage",
        )
        identity_node.setdefault("inputs", {})["image"] = identity_image_name
        inputs["ref_images.ref_image_0"] = [identity_node_id, 0]

    set_duration_input(workflow, label, CHARACTER_REFERENCE_DURATION_SECONDS)
    set_node_input(
        workflow,
        PROMPT_NODE_NAME,
        "text",
        build_character_reference_h3_prompt(
            character_description,
            has_identity_reference=bool(identity_image_name),
            visual_style=visual_style,
        ),
        label,
        "DPRandomGenerator",
    )
    set_node_input(
        workflow, STEPS_NODE_NAME, "value", steps, label, "INTConstant",
    )
    set_node_input(
        workflow,
        NOISE_NODE_NAME,
        "noise_seed",
        generate_random_seed() if noise_seed is None else int(noise_seed),
        label,
        "RandomNoise",
    )
    set_node_input(
        workflow, QUALITY_NODE_NAME, "value", megapixels, label, "FloatConstant",
    )
    character_width, character_height = character_reference_resolution(megapixels)
    conditioning["inputs"]["width"] = character_width
    conditioning["inputs"]["height"] = character_height
    suffix = (
        f"_picture_{int(picture_number):03d}"
        if picture_number is not None else ""
    )
    set_node_input(
        workflow,
        SAVE_VIDEO_NODE_NAME,
        "filename_prefix",
        f"video/state/character_reference{suffix}",
        label,
        "SaveVideo",
    )
    configure_lora_chain(workflow, normalize_lora_list(loras), label)
    return workflow

def prepare_location_reference_workflow(
    setting_description,
    megapixels,
    steps=6,
    loras=None,
    noise_seed=None,
):
    """Prepare a character-free three-second static-environment reference render."""
    workflow = load_workflow(INITIAL_WORKFLOW_FILE)
    label = f"location reference workflow '{INITIAL_WORKFLOW_FILE}'"
    validate_workflow(workflow, label, is_append=False)
    _, conditioning = find_workflow_node(
        workflow,
        INITIAL_REFERENCE_CONDITIONING_NODE_NAME,
        label,
        "MiniMaxH3ReferenceToVideo",
    )
    inputs = conditioning.setdefault("inputs", {})
    for key in list(inputs):
        if (
            str(key).startswith("ref_images.")
            or str(key).startswith("ref_videos.")
            or str(key).startswith("ref_video_audios.")
        ):
            inputs.pop(key, None)
    inputs.pop("ref_images", None)
    inputs.pop("ref_videos", None)
    inputs.pop("ref_video_audios", None)

    set_duration_input(
        workflow,
        label,
        LOCATION_REFERENCE_DURATION_SECONDS,
    )
    set_node_input(
        workflow,
        PROMPT_NODE_NAME,
        "text",
        build_location_reference_h3_prompt(setting_description),
        label,
        "DPRandomGenerator",
    )
    set_node_input(
        workflow, STEPS_NODE_NAME, "value", steps, label, "INTConstant",
    )
    set_node_input(
        workflow,
        NOISE_NODE_NAME,
        "noise_seed",
        generate_random_seed() if noise_seed is None else int(noise_seed),
        label,
        "RandomNoise",
    )
    set_node_input(
        workflow, QUALITY_NODE_NAME, "value", megapixels, label, "FloatConstant",
    )
    set_node_input(
        workflow,
        SAVE_VIDEO_NODE_NAME,
        "filename_prefix",
        "video/state/location_reference",
        label,
        "SaveVideo",
    )
    configure_lora_chain(workflow, normalize_lora_list(loras), label)
    return workflow

def strip_video_audio(video_path):
    """Atomically remove every audio stream without re-encoding video."""
    source_path = _validate_location_reference_path(video_path)
    directory = os.path.dirname(source_path)
    suffix = os.path.splitext(source_path)[1] or ".mp4"
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".silent_location_reference_",
        suffix=suffix,
        dir=directory,
    )
    os.close(descriptor)
    try:
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            source_path,
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-an",
            temporary_path,
        ]
        try:
            subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as error:
            detail = getattr(error, "stderr", "") or str(error)
            raise RuntimeError(
                f"Failed to strip audio from location reference {source_path}: "
                f"{str(detail).strip()}"
            ) from error
        _validate_location_reference_path(temporary_path)
        os.replace(temporary_path, source_path)
        return source_path
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)

def prepare_initial_workflow(
    duration,
    megapixels,
    h3_prompt,
    segment_number,
    steps=6,
    loras=None,
    lora_override=None,
    noise_seed=None,
    output_prefix=None,
    location_reference_video_path=None,
    character_reference_images=None,
    excluded_picture_ids=None,
):
    if lora_override is not None:
        if loras:
            raise ValueError("Pass loras or lora_override, not both.")
        loras = [lora_override]
    workflow = load_workflow(INITIAL_WORKFLOW_FILE)
    label = f"initial workflow '{INITIAL_WORKFLOW_FILE}'"
    validate_workflow(workflow, label, is_append=False)
    prune_missing_reference_images(
        workflow,
        label,
        "initial",
        excluded_picture_ids=excluded_picture_ids,
    )
    attach_character_reference_images(
        workflow,
        label,
        "initial",
        character_reference_images,
    )
    if location_reference_video_path:
        connect_location_reference_video(
            workflow,
            label,
            location_reference_video_path,
            reuse_existing_loader=True,
        )

    set_duration_input(workflow, label, duration)
    set_node_input(
        workflow, PROMPT_NODE_NAME, "text", h3_prompt,
        label, "DPRandomGenerator"
    )
    set_node_input(
        workflow, STEPS_NODE_NAME, "value", steps,
        label, "INTConstant"
    )
    set_node_input(
        workflow, NOISE_NODE_NAME, "noise_seed",
        generate_random_seed() if noise_seed is None else int(noise_seed),
        label, "RandomNoise"
    )
    set_node_input(
        workflow, QUALITY_NODE_NAME, "value", megapixels,
        label, "FloatConstant"
    )
    set_node_input(
        workflow, SAVE_VIDEO_NODE_NAME, "filename_prefix",
        output_prefix or f"video/segment_{segment_number:04d}",
        label, "SaveVideo"
    )
    configure_lora_chain(workflow, loras, label)
    return workflow

def _next_workflow_node_id(workflow):
    numeric_ids = []
    for node_id in workflow:
        try:
            numeric_ids.append(int(node_id))
        except (TypeError, ValueError):
            continue
    next_node_id = max(numeric_ids, default=0) + 1
    while str(next_node_id) in workflow or next_node_id in workflow:
        next_node_id += 1
    return str(next_node_id)

def prepare_append_workflow(
    duration,
    h3_prompt,
    previous_video_path,
    segment_number,
    steps=6,
    loras=None,
    lora_override=None,
    excluded_picture_ids=None,
    noise_seed=None,
    output_prefix=None,
    location_reference_video_path=None,
    character_reference_images=None,
    *, megapixels=None,
):
    if lora_override is not None:
        if loras:
            raise ValueError("Pass loras or lora_override, not both.")
        loras = [lora_override]
    workflow = load_workflow(APPEND_WORKFLOW_FILE)
    label = f"append workflow '{APPEND_WORKFLOW_FILE}'"
    validate_workflow(workflow, label, is_append=True)
    removed_picture_ids, picture_slot_map = prune_missing_reference_images(
        workflow,
        label,
        "append",
        excluded_picture_ids=excluded_picture_ids,
        return_picture_slot_map=True,
    )
    generated_picture_ids = {
        int(record["picture_number"])
        for record in normalize_character_reference_images(
            character_reference_images
        ).values()
    }
    h3_prompt = _condition_append_prompt_for_h3(
        h3_prompt,
        removed_picture_ids,
        picture_slot_map,
        protected_picture_ids=generated_picture_ids,
    )
    attach_character_reference_images(
        workflow,
        label,
        "append",
        character_reference_images,
    )

    previous_video_path = os.path.abspath(os.fspath(previous_video_path))
    if (
        not os.path.isfile(previous_video_path)
        or os.path.getsize(previous_video_path) == 0
    ):
        raise FileNotFoundError(
            f"Previous video is missing or empty: {previous_video_path}"
        )

    set_node_input(
        workflow, QUALITY_NODE_NAME, "value",
        DEFAULT_GENERATED_PROMPT_MEGAPIXELS if megapixels is None else megapixels,
        label, "FloatConstant",
    )
    set_duration_input(workflow, label, h3_guide_render_duration(duration))
    set_node_input(
        workflow, PROMPT_NODE_NAME, "text", h3_prompt,
        label, "DPRandomGenerator"
    )
    set_node_input(
        workflow, STEPS_NODE_NAME, "value", steps,
        label, "INTConstant"
    )
    set_node_input(
        workflow,
        LOAD_VIDEO_NODE_NAME,
        "video",
        previous_video_path,
        label,
        "VHS_LoadVideoPath",
    )
    # MiniMax H3 consumes the decoded frame sequence from output 0 and the
    # paired soundtrack from output 2. Keep the loader in H3 mode even when a
    # GUI export omitted or changed the optional format widget.
    set_node_input(
        workflow,
        LOAD_VIDEO_NODE_NAME,
        "format",
        "H3",
        label,
        "VHS_LoadVideoPath",
    )
    skip_first_frames, frame_load_cap = h3_guide_tail_window(previous_video_path)
    console_log(
        f"APPEND GUIDE: source_frames={skip_first_frames + frame_load_cap}, "
        f"skip_first_frames={skip_first_frames}, frame_load_cap={frame_load_cap}, "
        f"raw_target_frames={h3_guide_render_frame_count(duration)}."
    )
    set_node_input(
        workflow,
        LOAD_VIDEO_NODE_NAME,
        "skip_first_frames",
        skip_first_frames,
        label,
        "VHS_LoadVideoPath",
    )
    set_node_input(
        workflow,
        LOAD_VIDEO_NODE_NAME,
        "frame_load_cap",
        frame_load_cap,
        label,
        "VHS_LoadVideoPath",
    )
    continuation_save_nodes = [
        node
        for node in workflow.values()
        if isinstance(node, dict)
        and node.get("_meta", {}).get("title") == SAVE_CONTINUATION_VIDEO_NODE_NAME
        and node.get("class_type") == "SaveVideo"
    ]
    if continuation_save_nodes:
        continuation_save_nodes[0]["inputs"]["filename_prefix"] = (
            f"{output_prefix}_continuation"
            if output_prefix
            else f"video/continuation_frames/segment_{segment_number:04d}"
        )
    set_node_input(
        workflow, SAVE_VIDEO_NODE_NAME, "filename_prefix",
        output_prefix or f"video/segment_{segment_number:04d}",
        label, "SaveVideo"
    )
    set_node_input(
        workflow, NOISE_NODE_NAME, "noise_seed",
        generate_random_seed() if noise_seed is None else int(noise_seed),
        label, "RandomNoise"
    )
    connect_append_workflow_inputs(workflow, label)
    if location_reference_video_path:
        connect_location_reference_video(
            workflow,
            label,
            location_reference_video_path,
            reuse_existing_loader=False,
        )
    configure_lora_chain(workflow, loras, label)
    return workflow

def trim_video_start(
    input_path,
    output_path,
    trim_seconds,
    duration_seconds=None,
    *,
    crf=18,
    preset="medium",
):
    command = [
        "ffmpeg", "-y",
        "-i", input_path,
        "-ss", f"{trim_seconds:.6f}",
    ]
    if duration_seconds is not None:
        command.extend(["-t", f"{duration_seconds:.6f}"])
    command.extend([
        "-c:v", "libx264",
        "-preset", str(preset),
        "-crf", str(crf),
        "-c:a", "aac",
        "-b:a", "192k",
        output_path,
    ])
    subprocess.run(command, check=True)

def postprocess_guided_append_video(
    video_path,
    segment_number,
    delivered_duration,
):
    """Remove the full native Guide overlap before stitching."""
    pretrim_frames = APPEND_GUIDE_CONTEXT_FRAMES
    output_path = os.path.join(
        os.path.dirname(video_path),
        f"guided_{os.path.basename(video_path)}",
    )
    trim_video_start(
        video_path,
        output_path,
        pretrim_frames / FRAME_RATE,
        duration_seconds=float(delivered_duration),
        crf=0,
        preset="ultrafast",
    )
    if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        raise RuntimeError(
            f"Guided append postprocess failed for segment {segment_number}: "
            f"{output_path}"
        )
    console_log(
        f"Native Guide overlap: removed all {APPEND_GUIDE_CONTEXT_FRAMES} "
        "frames after render; guided segments require no additional seam trim."
    )
    return output_path

def require_existing_beats(path, total_segments):
    """Read user-selected beats without any fallback that rewrites the file."""
    try:
        beats = load_beats(path)
    except (OSError, ValueError) as error:
        raise BeatGenerationError(
            f"Existing mode requires a valid beats.txt: {error}"
        ) from error
    if not beats or len(beats) != total_segments:
        raise BeatGenerationError(
            f"Existing mode requires exactly {total_segments} beats; "
            f"beats.txt contains {len(beats)}. Update the segment count or beats.txt."
        )
    return beats


def main(argv=None):
    import pipeline
    engine = sys.modules[__name__]
    return pipeline.run(pipeline.parse_args(engine, argv), engine)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
