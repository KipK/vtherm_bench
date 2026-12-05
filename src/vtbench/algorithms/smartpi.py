"""SmartPI adapter. Every private SmartPI name used by the bench belongs in this module."""

from __future__ import annotations

from .base import AlgorithmAdapter, ImportCheck, register


class SmartPIAdapter(AlgorithmAdapter):
    name = "smartpi"
    import_check = ImportCheck(
        arm_package="custom_components.vtherm_smartpi",
        modules=(
            "custom_components.vtherm_smartpi.algo",
            "custom_components.vtherm_smartpi.handler",
            "custom_components.vtherm_smartpi.smartpi",
        ),
    )

    def dependency_packages(self) -> dict[str, str]:
        return {"vtherm_api": "vtherm_api"}


register(SmartPIAdapter())
