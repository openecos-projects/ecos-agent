"""Expose each packaged numbered playbook as both a resource and a prompt."""

from importlib.resources import files

from ecos_agent.contracts.loader import CONTRACT
from ecos_agent.core.models import PromptSpec, ResourceSpec


def load_playbooks() -> tuple[list[ResourceSpec], list[PromptSpec]]:
    resources = []
    prompts = []
    for item in CONTRACT["playbooks"]:
        path = files("ecos_agent.knowledge.playbooks").joinpath(item["filename"])
        text = path.read_bytes().decode("utf-8")
        title = text.splitlines()[0].removeprefix("# ")
        resources.append(ResourceSpec(item["uri"], title, text))
        prompts.append(PromptSpec(item["promptName"], title, text))
    return resources, prompts
