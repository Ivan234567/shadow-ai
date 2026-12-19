"""Generate a structured, source-linked playbook from exact recording gestures."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..providers import ProviderError
from ..providers.runtime import ProviderLLM
from .params import parameter_schema

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _parse_json_object(text: str) -> dict | None:
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(cleaned[start:end + 1])
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _string(value: Any, limit: int = 4000) -> str:
    return str(value or "").strip()[:limit]


def _fallback_annotation(gesture: dict) -> dict:
    action = gesture.get("action") or {}
    label = gesture.get("label") or "Действие"
    if action.get("type") == "text":
        instruction = f"Введите текст «{action.get('text', '')}»."
    else:
        instruction = label + "."
    return {
        "title": label,
        "instruction": instruction,
        "expected": "Действие выполнено; проверьте экран.",
    }


class PlaybookGenerator:
    def __init__(self, providers) -> None:
        self.providers = providers
        self.warnings: list[str] = []
        self._vision = self._role_llm("vision")
        self._planner = self._role_llm("planner")
        self._checker = self._role_llm("checker")

    def _role_llm(self, role: str):
        try:
            return ProviderLLM(self.providers, role)
        except Exception as error:  # noqa: BLE001 — модель не назначена, работаем детерминированно
            self.warnings.append(f"Роль {role} недоступна: {str(error)[:260]}")
            return None

    @staticmethod
    def _frame_path(recording: dict, frame_id: str | None) -> Path | None:
        if not frame_id:
            return None
        frame = recording.get("frames", {}).get(frame_id)
        if not frame or not frame.get("path"):
            return None
        path = recording["directory"] / frame["path"]
        return path if path.is_file() else None

    def _annotate(self, recording: dict, gesture: dict, index: int, total: int) -> dict:
        if self._vision is None:
            return _fallback_annotation(gesture)
        images = []
        before = self._frame_path(recording, gesture.get("before_frame"))
        after = self._frame_path(recording, gesture.get("after_frame"))
        if before:
            images.append(before)
        if after and (after != before):
            images.append(after)
        if len(images) == 2:
            image_note = "На изображениях: первое — до действия, второе — после действия."
        elif images:
            image_note = "На изображении — кадр действия."
        else:
            image_note = "Изображений для этого действия нет."
        coord_note = ""
        if gesture.get("type") == "click":
            action = gesture.get("action") or {}
            if action.get("x") is not None and action.get("y") is not None:
                coord_note = (
                    f"Точка клика в пикселях кадра «до»: x={action.get('x')}, y={action.get('y')} "
                    "(0,0 — левый верхний угол). "
                )
        text = (
            "Ты анализируешь запись действий пользователя для создания регламента.\n"
            f"Действие {index + 1} из {total}: {gesture.get('label', '')}\n"
            f"Тип действия: {gesture.get('type', '')}. {image_note}\n"
            f"{coord_note}Описывай именно то, что находится в точке клика. Не путай её с "
            "кнопками или плашкой записи, которые просто видны на экране. Если после действия "
            "ничего не изменилось, напиши, что видимого эффекта нет, и не придумывай результат.\n"
            "Верни только JSON без пояснений и без Markdown:\n"
            '{"title":"краткое название шага","instruction":"что сделать исполнителю",'
            '"expected":"как убедиться, что шаг выполнен","recognized_text":"если в действии был ввод текста, иначе пустая строка"}\n'
            "Пиши по-русски, коротко. Не придумывай действия, которых нет."
        )
        try:
            message = self._vision.create_text_image_message(text, images) if images else self._vision.create_text_message(text)
            response = self._vision.get_completion([message], timeout=120, max_completion_tokens=500)
            data = _parse_json_object(response)
            if not data:
                raise ValueError("модель вернула не JSON")
            fallback = _fallback_annotation(gesture)
            annotation = {
                "title": _string(data.get("title"), 160) or fallback["title"],
                "instruction": _string(data.get("instruction")) or fallback["instruction"],
                "expected": _string(data.get("expected")) or fallback["expected"],
            }
            recognized = _string(data.get("recognized_text"), 2000)
            if recognized and gesture.get("type") == "text" and not gesture["action"].get("text"):
                gesture["action"]["text"] = recognized
            return annotation
        except Exception as error:  # noqa: BLE001 — визуальная аннотация не должна ломать срез
            self.warnings.append(
                f"vision не описал действие {index + 1}: {str(error)[:240]}"
            )
            return _fallback_annotation(gesture)

    def _plan(self, gestures: list[dict], annotations: list[dict], title: str) -> dict | None:
        if self._planner is None:
            return None
        payload = [
            {"index": index, **annotation, "action": gestures[index].get("label", "")}
            for index, annotation in enumerate(annotations)
        ]
        prompt = (
            "Ты — планировщик регламента. Ниже жесты одной записи пользователя в хронологическом порядке.\n"
            "Собери из них короткий упорядоченный пошаговый регламент. Объединяй в один шаг только "
            "последовательные жесты, которые образуют одно логическое действие. Не выбрасывай жесты.\n"
            f"Запись называется: «{title}».\n"
            "Верни только JSON без Markdown:\n"
            '{"goal":"цель регламента","steps":[{"gestures":[0],"title":"...","instruction":"...","expected":"..."}],'
            '"parameters":[{"name":"имя","description":"что подставить"}]}\n'
            "Массив gestures внутри шага — целые индексы из списка ниже. Если параметр не нужен, "
            'верни "parameters":[]. Пиши по-русски, инструкции должны быть понятны человеку и исполнителю.\n'
            f"Жесты: {json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            response = self._planner.get_completion(
                [self._planner.create_text_message(prompt)],
                timeout=120,
                max_completion_tokens=1800,
            )
            data = _parse_json_object(response)
            return data
        except Exception as error:  # noqa: BLE001
            self.warnings.append(f"planner недоступен: {str(error)[:240]}")
            return None

    @staticmethod
    def _validate_plan(plan: dict | None, count: int) -> tuple[list[dict] | None, list[dict]]:
        if not isinstance(plan, dict):
            return None, []
        raw_steps = plan.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return None, []
        used: set[int] = set()
        steps: list[dict] = []
        for raw in raw_steps:
            if not isinstance(raw, dict):
                return None, []
            indexes = raw.get("gestures")
            if not isinstance(indexes, list) or not indexes:
                return None, []
            normalized = []
            for value in indexes:
                if not isinstance(value, int) or isinstance(value, bool):
                    return None, []
                if value < 0 or value >= count or value in used:
                    return None, []
                normalized.append(value)
            if normalized != list(range(min(normalized), max(normalized) + 1)):
                return None, []
            used.update(normalized)
            steps.append({
                "gestures": normalized,
                "title": _string(raw.get("title"), 200),
                "instruction": _string(raw.get("instruction")),
                "expected": _string(raw.get("expected"), 2000),
            })
        if used != set(range(count)):
            return None, []
        if [step["gestures"][0] for step in steps] != sorted(step["gestures"][0] for step in steps):
            return None, []
        parameters = []
        if isinstance(plan.get("parameters"), list):
            for item in plan["parameters"]:
                if isinstance(item, dict) and _string(item.get("name"), 80):
                    parameters.append({
                        "name": _string(item.get("name"), 80),
                        "description": _string(item.get("description"), 300),
                    })
        return steps, parameters

    def _fallback_steps(self, gestures: list[dict], annotations: list[dict]) -> list[dict]:
        return [
            {"gestures": [index], **annotation}
            for index, annotation in enumerate(annotations)
        ]

    def _check(self, content: dict, gestures: list[dict]) -> dict:
        if self._checker is None:
            return {"ok": False, "issues": ["Роль проверки недоступна"], "warnings": list(self.warnings)}
        payload = {
            "goal": content.get("goal"),
            "steps": [
                {"title": step.get("title"), "instruction": step.get("instruction"), "expected": step.get("expected")}
                for step in content.get("steps") or []
            ],
            "gesture_count": len(gestures),
        }
        prompt = (
            "Ты проверяешь черновик регламента, собранный из записи действий. "
            "Найди только существенные проблемы: пропущенные действия, неясные проверки результата, "
            "опасные или неоднозначные инструкции. Не переписывай регламент.\n"
            "Верни только JSON без Markdown: {\"ok\":true,\"issues\":[]} или "
            "{\"ok\":false,\"issues\":[\"краткая проблема\"]}.\n"
            f"Черновик: {json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            response = self._checker.get_completion(
                [self._checker.create_text_message(prompt)],
                timeout=90,
                max_completion_tokens=700,
            )
            data = _parse_json_object(response)
            if not data:
                raise ValueError("модель вернула не JSON")
            issues = data.get("issues") if isinstance(data.get("issues"), list) else []
            issues = [_string(item, 600) for item in issues if _string(item, 600)]
            return {"ok": bool(data.get("ok")) and not issues, "issues": issues, "warnings": list(self.warnings)}
        except Exception as error:  # noqa: BLE001
            self.warnings.append(f"checker недоступен: {str(error)[:240]}")
            return {"ok": False, "issues": ["Автопроверка не выполнена"], "warnings": list(self.warnings)}

    def generate(self, recording: dict, gestures: list[dict], *, title: str = "") -> tuple[dict, dict]:
        if not gestures:
            raise ValueError("В записи нет действий для регламента")
        self.warnings.clear()
        annotations = [self._annotate(recording, gesture, index, len(gestures)) for index, gesture in enumerate(gestures)]
        plan = self._plan(gestures, annotations, title or recording.get("manifest", {}).get("title", ""))
        planned_steps, parameters = self._validate_plan(plan, len(gestures))
        if planned_steps is None:
            if plan is not None:
                self.warnings.append("planner вернул некорректную структуру шагов")
            planned_steps = self._fallback_steps(gestures, annotations)
            goal = f"Выполнить действия из записи «{title or recording.get('manifest', {}).get('title', '')}»"
        else:
            goal = _string(plan.get("goal"), 2000) or f"Выполнить действия из записи «{title}»"
        if not parameters and plan and isinstance(plan.get("parameters"), list):
            parameters = [
                {"name": _string(item.get("name"), 80), "description": _string(item.get("description"), 300)}
                for item in plan["parameters"]
                if isinstance(item, dict) and _string(item.get("name"), 80)
            ]

        steps = []
        for index, raw_step in enumerate(planned_steps):
            group = raw_step["gestures"]
            first_annotation = annotations[group[0]]
            actions = []
            observation_ids = []
            frames = []
            for gesture_index in group:
                gesture = gestures[gesture_index]
                actions.append(gesture.get("action") or {})
                observation_ids.extend(gesture.get("observation_ids") or [])
                frames.append({
                    "gesture_id": gesture.get("id"),
                    "before_frame": gesture.get("before_frame"),
                    "after_frame": gesture.get("after_frame"),
                })
            steps.append({
                "id": f"step-{index + 1}",
                "title": raw_step.get("title") or first_annotation.get("title", ""),
                "instruction": raw_step.get("instruction") or first_annotation.get("instruction", ""),
                "expected": raw_step.get("expected") or first_annotation.get("expected", ""),
                "actions": actions,
                "source": {"observation_ids": observation_ids, "frames": frames},
            })

        content = {
            "goal": goal,
            "steps": steps,
            "parameters": parameters,
            "defaults": {},
        }
        content["parameters"] = parameter_schema(content)
        review = self._check(content, gestures) if self._checker is not None else {
            "ok": False, "issues": ["Роль проверки недоступна"], "warnings": list(self.warnings)
        }
        return content, review
