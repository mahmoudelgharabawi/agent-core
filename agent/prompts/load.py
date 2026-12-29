"""Load the text we give the model: assistant brief, instructions, skills, task."""

import re

from agent.config import PROMPTS

DEFAULT_TOOLS = (
    "Bash,Read,Edit,Write,Grep,Glob,duckduckgo_search,duckduckgo_fetch,Skill,Task,"
    "set_followup,create_schedule,list_timers,cancel_timer"
)


def _read(path, fallback=""):
    return path.read_text() if path.is_file() else fallback


def _strip_front_matter(text):
    if text.startswith("---"):
        return text.split("---", 2)[-1].strip()
    return text.strip()


def assistant_prompt():
    """prompts/assistant.md, the system text for a normal turn."""
    return _strip_front_matter(
        _read(
            PROMPTS / "assistant.md",
            "You are a personal assistant. Answer the person, then stop.",
        )
    )


def instructions():
    """prompts/instructions.md, with @file lines replaced by those files."""
    path = PROMPTS / "instructions.md"
    if not path.is_file():
        return ""

    def include(match):
        target = PROMPTS / match.group(1)
        try:
            return target.read_text()
        except OSError:
            return ""

    return re.sub(r"(?m)^@(\S+)\s*$", include, path.read_text())


def skill_text(name=None):
    """One skill's instructions, or a list of installed skills."""
    root = PROMPTS / "skills"
    if name:
        path = root / name / "SKILL.md"
        if not path.is_file():
            return None
        return _strip_front_matter(path.read_text())
    lines = []
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            path = folder / "SKILL.md"
            if not path.is_file():
                continue
            description = ""
            text = path.read_text()
            if text.startswith("---"):
                for line in text.split("---", 2)[1].splitlines():
                    if line.startswith("description:"):
                        description = line.split(":", 1)[1].strip()
            lines.append(f"- {folder.name}: {description}")
    return (
        "Skills you can open with the Skill tool:\n" + "\n".join(lines) if lines else ""
    )


def list_skills():
    """Skill names and descriptions for the chat site."""
    rows = []
    root = PROMPTS / "skills"
    if not root.is_dir():
        return rows
    for folder in sorted(root.iterdir()):
        path = folder / "SKILL.md"
        if not path.is_file():
            continue
        description = ""
        text = path.read_text()
        if text.startswith("---"):
            for line in text.split("---", 2)[1].splitlines():
                if line.startswith("description:"):
                    description = line.split(":", 1)[1].strip()
        rows.append({"name": folder.name, "description": description})
    return rows


def add_skill(name, description, body):
    """Write prompts/skills/<name>/SKILL.md. Returns (skill, error)."""
    slug = re.sub(r"[^a-z0-9-]+", "-", (name or "").strip().lower()).strip("-")
    if not slug:
        return None, "Give the skill a short name, such as notes."
    description = (description or "").strip() or slug
    body = (body or "").strip()
    if not body:
        return None, "Write the skill instructions."
    folder = PROMPTS / "skills" / slug
    path = folder / "SKILL.md"
    if path.exists():
        return None, f"A skill named {slug} already exists."
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {slug}\ndescription: {description}\n---\n\n# {slug}\n\n{body}\n",
        encoding="utf-8",
    )
    return {"name": slug, "description": description}, None


def task_prompt():
    path = PROMPTS / "task.md"
    return _strip_front_matter(
        _read(path, "Do the task fully, then report what you did.")
    )


def build_system(job):
    parts = [job.get("system") or "", instructions()]
    if "Skill" in (job.get("tools") or ""):
        parts.append(skill_text() or "")
    return "\n\n".join(part.strip() for part in parts if part and part.strip())
