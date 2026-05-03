from __future__ import annotations

from typing_extensions import override

from langflow.services.factory import ServiceFactory
from langflow.services.human_input.service import HumanInputService


class HumanInputServiceFactory(ServiceFactory):
    def __init__(self) -> None:
        super().__init__(HumanInputService)

    @override
    def create(self):
        return HumanInputService()
