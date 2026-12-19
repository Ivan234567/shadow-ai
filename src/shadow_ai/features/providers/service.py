"""Provider profiles, role assignments and credentials backed by local files."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path

from . import client
from .client import ProviderError
from .models import (
    DEFAULT_PROFILE_ID,
    PROVIDER_KINDS,
    ROLE_DEFINITIONS,
    ROLE_IDS,
    ProviderProfile,
    ResolvedModel,
    default_profiles,
    kind_public,
    model_capabilities,
)
from .secrets import DpapiSecretStore

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _profile_from_dict(data: dict) -> ProviderProfile:
    return ProviderProfile(
        id=str(data["id"]),
        label=str(data.get("label") or data["id"]),
        kind=str(data["kind"]),
        base_url=str(data.get("base_url") or PROVIDER_KINDS[str(data["kind"])]["base_url"]),
        default_model=str(data.get("default_model") or ""),
    )


class ProviderService:
    def __init__(self, data_dir: Path | str, *, secret_store=None) -> None:
        self.data_dir = Path(data_dir)
        self.config_path = self.data_dir / "providers.json"
        self._secrets = secret_store or DpapiSecretStore(
            self.data_dir / "provider-secrets.json"
        )
        self._lock = threading.RLock()
        self._config: dict | None = None

    # --------------------------------------------------------------- config IO
    def _default_config(self) -> dict:
        return {
            "version": 1,
            "profiles": [
                {
                    "id": profile.id,
                    "label": profile.label,
                    "kind": profile.kind,
                    "base_url": profile.base_url,
                    "default_model": profile.default_model,
                }
                for profile in default_profiles()
            ],
            "roles": {
                role: {
                    "provider_id": DEFAULT_PROFILE_ID,
                    "model": "deepseek-flash",
                }
                for role in ROLE_IDS
            },
        }

    def _load(self) -> dict:
        if self.config_path.exists():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raise ProviderError("Файл настроек провайдеров повреждён") from None
            if not isinstance(data, dict):
                raise ProviderError("Файл настроек провайдеров повреждён")
            profiles = []
            for item in data.get("profiles") or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                if item.get("kind") not in PROVIDER_KINDS:
                    continue
                profiles.append(item)
            roles = {
                role: value
                for role, value in (data.get("roles") or {}).items()
                if role in ROLE_IDS and isinstance(value, dict)
            }
            result = {
                "version": int(data.get("version") or 1),
                "profiles": profiles,
                "roles": roles,
            }
            return result
        return self._default_config()

    def _save(self, config: dict) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temp = self.config_path.with_name(self.config_path.name + ".tmp")
        temp.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp, self.config_path)

    def _cfg(self) -> dict:
        if self._config is None:
            self._config = self._load()
        return self._config

    # ------------------------------------------------------------- credentials
    def _key_for(self, profile: ProviderProfile) -> tuple[str, str]:
        try:
            stored = self._secrets.get(profile.id)
        except ProviderError:
            stored = None
        if stored:
            return stored, "stored"
        env_name = str(PROVIDER_KINDS[profile.kind].get("api_key_env") or "")
        value = os.environ.get(env_name, "") if env_name else ""
        return (value, "env") if value else ("", "none")

    # ------------------------------------------------------------- public view
    def _profile_public(self, profile: ProviderProfile) -> dict:
        key, source = self._key_for(profile)
        definition = PROVIDER_KINDS[profile.kind]
        return {
            "id": profile.id,
            "label": profile.label,
            "kind": profile.kind,
            "kind_label": definition["label"],
            "base_url": profile.base_url,
            "default_model": profile.default_model,
            "has_key": bool(key),
            "key_source": source,
            "requires_key": bool(definition["requires_key"]),
            "suggested_models": list(definition["suggested_models"]),
            "capabilities": model_capabilities(profile.kind, profile.default_model),
            "can_delete": profile.id != DEFAULT_PROFILE_ID,
        }

    def _assignment_public(self, assignment: dict | None, by_id: dict) -> dict | None:
        if not assignment:
            return None
        profile = by_id.get(assignment.get("provider_id"))
        if profile is None:
            return None
        model = str(assignment.get("model") or profile.default_model)
        fallbacks = []
        for item in assignment.get("fallbacks") or []:
            fallback = by_id.get(item.get("provider_id"))
            if fallback is None:
                continue
            fallback_model = str(item.get("model") or fallback.default_model)
            fallbacks.append({
                "provider_id": fallback.id,
                "provider_label": fallback.label,
                "model": fallback_model,
                "capabilities": model_capabilities(fallback.kind, fallback_model),
            })
        return {
            "provider_id": profile.id,
            "provider_label": profile.label,
            "model": model,
            "capabilities": model_capabilities(profile.kind, model),
            "fallbacks": fallbacks,
        }

    def public_config(self) -> dict:
        with self._lock:
            cfg = self._cfg()
            profiles = [_profile_from_dict(item) for item in cfg["profiles"]]
            by_id = {profile.id: profile for profile in profiles}
            roles = {
                role: self._assignment_public(cfg.get("roles", {}).get(role), by_id)
                for role in ROLE_IDS
            }
            return {
                "profiles": [self._profile_public(profile) for profile in profiles],
                "roles": roles,
                "role_definitions": list(ROLE_DEFINITIONS),
                "kinds": kind_public(),
                "default_profile_id": DEFAULT_PROFILE_ID,
            }

    # --------------------------------------------------------------- mutations
    def save_profile(
        self,
        *,
        profile_id: str | None,
        label: str,
        kind: str,
        base_url: str,
        default_model: str,
        api_key: str | None = None,
        clear_key: bool = False,
    ) -> dict:
        with self._lock:
            if kind not in PROVIDER_KINDS:
                raise ProviderError("Неизвестный тип провайдера")
            base_url = (base_url or "").strip().rstrip("/") or str(
                PROVIDER_KINDS[kind]["base_url"]
            )
            if not base_url.startswith(("http://", "https://")):
                raise ProviderError("Базовый URL должен начинаться с http:// или https://")
            if profile_id:
                if not _SAFE_ID.fullmatch(profile_id) or profile_id in ROLE_IDS:
                    raise ProviderError("Некорректный идентификатор профиля")
                if not any(item["id"] == profile_id for item in self._cfg()["profiles"]):
                    raise ProviderError("Профиль не найден")
            else:
                profile_id = "p-" + uuid.uuid4().hex[:10]
            label = label.strip()[:80] or str(PROVIDER_KINDS[kind]["label"])
            default_model = default_model.strip()[:200]
            profile = ProviderProfile(
                id=profile_id,
                label=label,
                kind=kind,
                base_url=base_url,
                default_model=default_model,
            )
            profiles = [p for p in self._cfg()["profiles"] if p["id"] != profile_id]
            profiles.append(
                {
                    "id": profile.id,
                    "label": profile.label,
                    "kind": profile.kind,
                    "base_url": profile.base_url,
                    "default_model": profile.default_model,
                }
            )
            self._cfg()["profiles"] = profiles
            self._save(self._cfg())
            if clear_key:
                self._secrets.delete(profile_id)
            elif api_key and api_key.strip():
                self._secrets.set(profile_id, api_key.strip())
            return self._profile_public(profile)

    def delete_profile(self, profile_id: str) -> None:
        with self._lock:
            if profile_id == DEFAULT_PROFILE_ID:
                raise ProviderError("Профиль DeepSeek по умолчанию удалить нельзя")
            cfg = self._cfg()
            cfg["profiles"] = [p for p in cfg["profiles"] if p["id"] != profile_id]
            new_roles = {}
            for role, value in (cfg.get("roles") or {}).items():
                fallbacks = [
                    item for item in (value.get("fallbacks") or [])
                    if item.get("provider_id") != profile_id
                ]
                if value.get("provider_id") == profile_id:
                    if not fallbacks:
                        continue
                    primary = fallbacks[0]
                    value = {
                        "provider_id": primary["provider_id"],
                        "model": primary.get("model", ""),
                        "fallbacks": fallbacks[1:],
                    }
                else:
                    value = {**value, "fallbacks": fallbacks}
                new_roles[role] = value
            cfg["roles"] = new_roles
            self._save(cfg)
            self._secrets.delete(profile_id)

    def set_role(
        self,
        role: str,
        provider_id: str,
        model: str,
        fallbacks: list[dict] | None = None,
    ) -> dict:
        with self._lock:
            if role not in ROLE_IDS:
                raise ProviderError("Неизвестная роль")
            roles = self._cfg().setdefault("roles", {})
            if not provider_id:
                roles.pop(role, None)
                self._save(self._cfg())
                return self.public_config()
            profiles = self._cfg()["profiles"]
            profile_data = next((p for p in profiles if p["id"] == provider_id), None)
            if profile_data is None:
                raise ProviderError("Профиль не найден")
            profile = _profile_from_dict(profile_data)
            selected = (model or "").strip()[:200] or profile.default_model
            if not selected:
                raise ProviderError("Укажите модель для роли")

            if fallbacks is None:
                previous = roles.get(role) or {}
                saved_fallbacks = [
                    {"provider_id": item.get("provider_id"), "model": item.get("model")}
                    for item in (previous.get("fallbacks") or [])
                    if isinstance(item, dict) and item.get("provider_id")
                ]
            else:
                if not isinstance(fallbacks, list):
                    raise ProviderError("Fallback должен быть списком")
                saved_fallbacks = []
                for item in fallbacks[:5]:
                    if not isinstance(item, dict):
                        continue
                    fallback_id = str(item.get("provider_id") or "")
                    fallback_data = next((p for p in profiles if p["id"] == fallback_id), None)
                    if fallback_data is None:
                        raise ProviderError("Fallback-профиль не найден")
                    fallback = _profile_from_dict(fallback_data)
                    fallback_model = (
                        str(item.get("model") or "").strip()[:200]
                        or fallback.default_model
                    )
                    if not fallback_model:
                        raise ProviderError("Укажите модель для fallback")
                    target = {"provider_id": fallback_id, "model": fallback_model}
                    if target == {"provider_id": provider_id, "model": selected}:
                        continue
                    if target not in saved_fallbacks:
                        saved_fallbacks.append(target)
            roles[role] = {
                "provider_id": provider_id,
                "model": selected,
                "fallbacks": saved_fallbacks[:5],
            }
            self._save(self._cfg())
            return self.public_config()

    # --------------------------------------------------------------- resolution
    def has_role(self, role: str) -> bool:
        with self._lock:
            value = (self._cfg().get("roles") or {}).get(role)
            return bool(value and value.get("provider_id"))

    def selected_summary(self, role: str) -> dict | None:
        with self._lock:
            assignment = (self._cfg().get("roles") or {}).get(role)
            if not assignment:
                return None
            profile_data = next(
                (p for p in self._cfg()["profiles"] if p["id"] == assignment.get("provider_id")),
                None,
            )
            if profile_data is None:
                return None
            profile = _profile_from_dict(profile_data)
            key, source = self._key_for(profile)
            return {
                "role": role,
                "profile_id": profile.id,
                "provider_label": profile.label,
                "provider_kind": profile.kind,
                "model": str(assignment.get("model") or profile.default_model),
                "has_key": bool(key),
                "key_source": source,
            }

    def _resolved_for(self, profile_data: dict, model: str) -> ResolvedModel:
        profile = _profile_from_dict(profile_data)
        key, _source = self._key_for(profile)
        if PROVIDER_KINDS[profile.kind]["requires_key"] and not key:
            raise ProviderError(f"Для профиля «{profile.label}» не задан API-ключ")
        selected = str(model or profile.default_model).strip()
        if not selected:
            raise ProviderError("Для роли не выбрана модель")
        return ResolvedModel(profile=profile, model=selected, api_key=key)

    def resolve_role(self, role: str) -> ResolvedModel | None:
        with self._lock:
            assignment = (self._cfg().get("roles") or {}).get(role)
            if not assignment:
                return None
            profile_data = next(
                (p for p in self._cfg()["profiles"] if p["id"] == assignment.get("provider_id")),
                None,
            )
            if profile_data is None:
                return None
            return self._resolved_for(profile_data, str(assignment.get("model") or ""))

    def resolve_chain(self, role: str) -> list[ResolvedModel]:
        with self._lock:
            assignment = (self._cfg().get("roles") or {}).get(role)
            if not assignment:
                raise ProviderError("Роль модели не назначена")
            profiles = {p["id"]: p for p in self._cfg()["profiles"]}
            targets = [
                (assignment.get("provider_id"), assignment.get("model")),
                *[
                    (item.get("provider_id"), item.get("model"))
                    for item in (assignment.get("fallbacks") or [])
                    if isinstance(item, dict)
                ],
            ]
            resolved: list[ResolvedModel] = []
            errors: list[str] = []
            seen: set[tuple[str, str]] = set()
            for provider_id, model in targets:
                profile_data = profiles.get(provider_id)
                if profile_data is None:
                    errors.append("профиль не найден")
                    continue
                selected = str(model or profile_data.get("default_model") or "")
                marker = (str(provider_id), selected)
                if marker in seen:
                    continue
                seen.add(marker)
                try:
                    resolved.append(self._resolved_for(profile_data, selected))
                except ProviderError as error:
                    errors.append(str(error))
            if not resolved:
                detail = "; ".join(dict.fromkeys(errors))
                raise ProviderError(
                    f"Нет доступной модели для роли «{role}»"
                    + (f": {detail}" if detail else "")
                )
            return resolved

    # ------------------------------------------------------------------ network
    def test_profile(self, profile_id: str) -> list[str]:
        with self._lock:
            profile_data = next(
                (p for p in self._cfg()["profiles"] if p["id"] == profile_id), None
            )
            if profile_data is None:
                raise ProviderError("Профиль не найден")
            profile = _profile_from_dict(profile_data)
            key, _source = self._key_for(profile)
            if PROVIDER_KINDS[profile.kind]["requires_key"] and not key:
                raise ProviderError(f"Для профиля «{profile.label}» не задан API-ключ")
        return client.list_models(profile, key)

    def complete(
        self,
        role: str,
        messages: list[dict],
        *,
        timeout: float = 120.0,
        max_tokens: int | None = None,
    ) -> tuple[str, dict]:
        targets = self.resolve_chain(role)
        errors: list[str] = []
        for resolved in targets:
            try:
                return client.complete(
                    resolved.profile,
                    resolved.api_key,
                    resolved.model,
                    messages,
                    timeout=timeout,
                    max_tokens=max_tokens,
                )
            except ProviderError as error:
                errors.append(
                    f"{resolved.profile.label} · {resolved.model}: {error}"
                )
        raise ProviderError("Все модели роли недоступны: " + " | ".join(errors))
