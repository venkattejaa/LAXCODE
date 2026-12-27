"""NVIDIA NIM. Get a free key at https://build.nvidia.com"""

from __future__ import annotations

from .openai import CompatibleProvider


class NvidiaNIMProvider(CompatibleProvider):
    """NVIDIA NIM"""

    label = "NVIDIA"
    default_base_url = "https://integrate.api.nvidia.com/v1"
    default_model = "nvidia/nemotron-3.5-super-vl-120b-a12b"

    # Names from older versions of LAXCODE. NVIDIA has retired all of these models.
    RETIRED = {
        "llama-3.1-8b",
        "llama-3.1-70b",
        "llama-3.1-405b",
        "nemotron-4-340b",
        "mistral-7b",
        "mixtral-8x7b",
        "gemma-2-9b",
        "gemma-2-27b",
        "phi-3-medium",
    }
