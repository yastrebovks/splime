"""Owner-reviewed Docker preparation projected into existing LocalPython tasks."""

from copy import deepcopy
from pathlib import Path
from threading import RLock
import hashlib
import json
import os
import shutil
import subprocess
from .database import safe_directory
from .validation import digest, new_id, validate
from .local_python.environment import write_json
from .local_python.service import PythonFailure, operation_id
from . import sandbox_profile as policy
from spl.daemon.docker_source import pin_engine, DockerSourceError

INSTALL_URL = "https://docs.docker.com/desktop/setup/install/mac-install/"


class ProposalGrant:
    def __init__(self, function_id, check):
        self.function_id = function_id
        self.check = check

    def verify(self, saved):
        if (
            self.function_id != saved["id"]
            or saved.get("state") not in {"draft", "approved"}
            or saved.get("trust_mode") != "docker_sandbox"
        ):
            raise PythonFailure("sandbox_proposal_changed", 409, "The reviewed proposal changed.")
        self.check()


class Sandbox:
    def __init__(self, python):
        self.python = python
        self.service = python.service
        self.root = python.environment.root / "sandbox"
        os.close(safe_directory(self.root))
        self.previews = self.root / "previews"
        os.close(safe_directory(self.previews))
        self.dependencies = self.root / "dependencies"
        os.close(safe_directory(self.dependencies))
        self.transfer_lock = RLock()

    def limits(self):
        return self.service.host.policy()["limits"]

    @staticmethod
    def editable(profile):
        return {
            **deepcopy(profile),
            "mounts": [{k: v for k, v in m.items() if k != "identity"} for m in profile["mounts"]],
        }

    def settings(self):
        path = self.root / "defaults.json"
        if path.exists():
            return json.loads(path.read_text())
        return {"revision": 0, "profile": policy.defaults(self.limits()), "notice": policy.NOTICE}

    def _protect_control_mounts(self, profile, endpoint=None):
        from spl.hardware import cache_directory

        protected = [
            Path("/tmp").resolve() / ("splime-native-" + str(os.getuid())),
            self.python.store.home,
            self.service.host.root,
            Path.home() / ".docker",
            cache_directory(),
        ]
        if endpoint:
            protected.append(Path(endpoint))
        for mount in profile["mounts"]:
            source = Path(mount["source"])
            if any(
                source == p.resolve() or p.resolve().is_relative_to(source) or source.is_relative_to(p.resolve())
                for p in protected
            ):
                policy.error(
                    "sandbox_control_mount_denied",
                    "Choose a narrower data folder. Personal state, Host authority, Docker control files and their parent folders cannot be exposed to generated/external code.",
                    403,
                )

    def binding(self, raw=None):
        binding = policy.bind(raw if raw is not None else self.editable(self.settings()["profile"]), self.limits())
        self._protect_control_mounts(binding["sandbox_profile"])
        return binding

    def preview(self, value):
        self.python._mutation()
        if type(value) is not dict or set(value) != {"profile"}:
            policy.error("sandbox_profile_invalid", "Preview one complete owner sandbox profile.")
        saved = {
            "id": new_id(),
            **self.binding(value["profile"]),
            "policy_revision": self.service.host.policy()["revision"],
        }
        saved["digest"] = digest(saved)
        write_json(self.previews / (saved["id"] + ".json"), saved)
        return saved

    def save_settings(self, value):
        self.python._mutation()
        if type(value) is not dict or set(value) != {
            "operation_id",
            "expected_revision",
            "preview_id",
            "preview_digest",
            "confirmations",
        }:
            policy.error("sandbox_profile_invalid", "Review the exact settings preview and each weakening before Save.")
        operation_id(value["operation_id"])
        validate("personal_id", value["preview_id"])
        with self.python.lock:
            current = self.settings()
            if current.get("operation_id") == value["operation_id"]:
                if current["command_digest"] != digest(value):
                    policy.error("idempotency_conflict", "This operation ID has different sandbox settings.", 409)
                return current
            if current["revision"] != value["expected_revision"]:
                policy.error("revision_conflict", "Sandbox defaults changed. Preview again.", 409)
            path = self.previews / (value["preview_id"] + ".json")
            if not path.is_file():
                policy.error("sandbox_preview_missing", "Preview sandbox defaults before saving.", 409)
            preview = json.loads(path.read_text())
            if (
                preview["digest"] != value["preview_digest"]
                or preview["policy_revision"] != self.service.host.policy()["revision"]
            ):
                policy.error("sandbox_preview_changed", "The preview or resource policy changed. Review again.", 409)
            policy.confirmations(preview["sandbox_weakenings"], value["confirmations"])
            saved = {
                "revision": current["revision"] + 1,
                "profile": preview["sandbox_profile"],
                "digest": preview["sandbox_digest"],
                "weakenings": preview["sandbox_weakenings"],
                "warnings": preview["sandbox_warnings"],
                "operation_id": value["operation_id"],
                "command_digest": digest(value),
                "notice": policy.NOTICE,
            }
            write_json(self.root / "defaults.json", saved)
            return saved

    def status(self):
        try:
            engine = pin_engine()
            info = engine.verify()
            image = engine.call(
                "GET",
                "/images/" + __import__("urllib.parse", fromlist=["quote"]).quote(policy.BASE_IMAGE, safe="") + "/json",
                missing=True,
            )
            return {
                "available": True,
                "ready": image is not None,
                "reason": "Docker Desktop and the pinned Python image are ready."
                if image
                else "Docker Desktop is available. Prepare the pinned Python image to run generated code.",
                "image": policy.BASE_IMAGE,
                "compressed_bytes": policy.BASE_COMPRESSED_BYTES,
                "install_url": INSTALL_URL,
                "architecture": info.get("Architecture"),
            }
        except (DockerSourceError, OSError, ValueError, subprocess.SubprocessError):
            return {
                "available": False,
                "ready": False,
                "reason": "Install or start Docker Desktop to run generated code. Other Personal features remain available.",
                "install_url": INSTALL_URL,
                "image": policy.BASE_IMAGE,
                "compressed_bytes": policy.BASE_COMPRESSED_BYTES,
            }

    def prepare_image(self, value):
        self.python._mutation()
        if (
            type(value) is not dict
            or set(value) != {"image", "consent"}
            or value["image"] != policy.BASE_IMAGE
            or value["consent"] is not True
        ):
            policy.error(
                "consent_required", "Approve the exact pinned Python image and its43.3MB compressed download.", 403
            )
        with self.transfer_lock:
            try:
                engine = pin_engine()
                if (
                    engine.call(
                        "GET",
                        "/images/"
                        + __import__("urllib.parse", fromlist=["quote"]).quote(policy.BASE_IMAGE, safe="")
                        + "/json",
                        missing=True,
                    )
                    is None
                ):
                    config = self.root / "docker-config"
                    os.close(safe_directory(config))
                    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "TMPDIR", "USER"}}
                    env["DOCKER_CONFIG"] = str(config)
                    task = self.python.start_preparation(
                        [shutil.which("docker"), "--host", "unix://" + engine.endpoint, "pull", policy.BASE_IMAGE],
                        env,
                        operation_id_value=__import__("uuid").uuid4().__str__(),
                        timeout=180,
                        name="Prepare Docker Python image",
                    )
                    import time

                    deadline = time.monotonic() + 185
                    while task["state"] not in {
                        "succeeded",
                        "failed",
                        "cancelled",
                        "timed_out",
                        "interrupted",
                        "unknown",
                    }:
                        if time.monotonic() >= deadline:
                            self.python.cancel(task["id"])
                            raise DockerSourceError(
                                "Image preparation END is unproven. Its task reservation remains held."
                            )
                        time.sleep(0.05)
                        task = self.python.task(task["id"])
                    if task["state"] != "succeeded" or not task["exit_confirmed"]:
                        raise DockerSourceError(
                            "The pinned image preparation did not complete. Check its preparation task in Tasks."
                        )
                engine.verify()
                if (
                    engine.call(
                        "GET",
                        "/images/"
                        + __import__("urllib.parse", fromlist=["quote"]).quote(policy.BASE_IMAGE, safe="")
                        + "/json",
                        missing=True,
                    )
                    is None
                ):
                    raise DockerSourceError("Docker did not confirm the exact pinned image.")
            except (DockerSourceError, OSError, ValueError, subprocess.SubprocessError) as exc:
                policy.error("docker_unavailable", str(exc), 409)
        return self.status()

    def preflight(self, saved):
        try:
            profile = policy.checked(saved["sandbox_profile"], self.limits(), captured=True)
            if digest(profile) != saved["sandbox_digest"]:
                policy.error(
                    "sandbox_profile_changed",
                    "The approved sandbox profile changed. Create and approve a new version.",
                    409,
                )
            engine = pin_engine()
            self._protect_control_mounts(profile, engine.endpoint)
            info = engine.verify()
            image = engine.call(
                "GET",
                "/images/" + __import__("urllib.parse", fromlist=["quote"]).quote(profile["image"], safe="") + "/json",
                missing=True,
            )
            if image is None:
                policy.error(
                    "docker_image_unavailable",
                    "Prepare the pinned Python image in Setup, or install your explicitly reviewed custom image. Images are never downloaded by a task.",
                    409,
                )
            if image.get("Config", {}).get("Volumes"):
                policy.error(
                    "sandbox_image_volumes",
                    "Custom images with implicit VOLUME mounts are unavailable. Use an image without implicit writable volumes.",
                    409,
                )
            lock = saved.get("dependency_lock")
            if saved["dependencies"] and not lock:
                policy.error(
                    "sandbox_dependencies_review_required",
                    "Review dependency metadata, exact binary wheels and download size before approving this sandbox version.",
                    409,
                )
            if lock:
                machine = {"arm64": "aarch64", "aarch64": "aarch64", "amd64": "x86_64", "x86_64": "x86_64"}.get(
                    info.get("Architecture")
                )
                if lock["machine"] != machine:
                    policy.error(
                        "sandbox_dependency_platform_changed",
                        "Docker CPU architecture differs from the reviewed dependency lock. Prepare a new version.",
                        409,
                    )
            return {"endpoint": engine.endpoint, "engine_id": engine.identity}
        except (DockerSourceError, OSError, ValueError, subprocess.SubprocessError) as exc:
            policy.error("docker_unavailable", str(exc), 409)

    def job(self, saved, arguments, directory, timeout, engine):
        public = directory / "public"
        os.close(safe_directory(public))
        public.chmod(0o755)
        files = {
            "entry.py": Path(__file__).with_name("sandbox_entry.py").read_bytes(),
            "runner.py": Path(__file__).with_name("local_python").joinpath("runner.py").read_bytes(),
            "source.py": saved["source"].encode(),
        }
        public_job = {
            "filename": saved["filename"],
            "entrypoint": saved["entrypoint"],
            "arguments": arguments,
            "dependency_lock": saved.get("dependency_lock"),
        }
        if saved.get("dependency_lock"):
            lock = saved["dependency_lock"]
            review = self._dependency_review(saved["dependency_review_id"])
            wheelhouse = public / "wheels"
            wheelhouse.mkdir(mode=0o755)
            for wheel in lock["packages"]:
                path = self.dependencies / review["id"] / "wheels" / wheel["filename"]
                if path.is_symlink() or not path.is_file() or path.stat().st_size != wheel["bytes"]:
                    policy.error("sandbox_dependency_changed", "A reviewed wheel changed. Prepare a new version.", 409)
                target = wheelhouse / wheel["filename"]
                shutil.copyfile(path, target)
                target.chmod(0o444)
                with target.open("rb") as stream:
                    if (
                        target.stat().st_size != wheel["bytes"]
                        or hashlib.file_digest(stream, "sha256").hexdigest() != wheel["sha256"]
                    ):
                        policy.error(
                            "sandbox_dependency_changed",
                            "The exact task copy differs from the reviewed wheel. No code was dispatched.",
                            409,
                        )
            files["requirements.lock"] = "\n".join(
                w["name"] + "==" + w["version"] + " --hash=sha256:" + w["sha256"] for w in lock["packages"]
            ).encode()
        profile = saved["sandbox_profile"]
        if profile["network"]["mode"] == "allowlist":
            from .sandbox_certificates import prepare

            ca, certs = prepare(directory / "proxy-private", profile["network"]["allowed_hosts"])
            files["proxy-ca.pem"] = ca
            cfg = {
                "allowed_hosts": profile["network"]["allowed_hosts"],
                "allow_private_hosts": profile["network"]["allow_private_hosts"],
                "certificates": certs,
            }
            proxy = directory / "proxy-private"
            (proxy / "proxy.py").write_bytes(Path(__file__).with_name("sandbox_proxy.py").read_bytes())
            (proxy / "proxy.py").chmod(0o444)
            (proxy / "config.json").write_text(json.dumps(cfg))
            (proxy / "config.json").chmod(0o444)
        files["job.json"] = json.dumps(public_job, allow_nan=False).encode()
        for name, data in files.items():
            (public / name).write_bytes(data)
            (public / name).chmod(0o444)
        limit = profile["limits"]["timeout_seconds"]
        return {
            "docker": engine,
            "sandbox_profile": profile,
            "sandbox_digest": saved["sandbox_digest"],
            "sandbox_weakenings": saved["sandbox_weakenings"],
            "sandbox_warnings": saved["sandbox_warnings"],
            "sandbox_warning_details": saved.get("sandbox_warning_details", {}),
            "timeout_seconds": min(timeout, limit) if limit is not None else timeout,
            "worker_result": str(directory / "unused-result.json"),
        }

    def _dependency_review(self, entity):
        validate("personal_id", entity)
        path = self.dependencies / entity / "review.json"
        if not path.is_file():
            policy.error("sandbox_dependency_review_missing", "Review exact dependency metadata first.", 409)
        return json.loads(path.read_text())

    def review_dependencies(self, entity, value, *, _review_id=None, _aborted=None, _on_accepted=None):
        self.python._mutation()
        if (
            type(value) is not dict
            or not {"source_digest", "consent_metadata_lookup"} <= set(value)
            or set(value) - {"source_digest", "consent_metadata_lookup", "confirm_suspicious_names"}
            or value["consent_metadata_lookup"] is not True
        ):
            policy.error(
                "consent_required", "Review these exact package names before a public PyPI metadata lookup.", 403
            )
        saved = self.python.functions.get(entity)
        if saved["source_digest"] != value["source_digest"] or saved.get("trust_mode") != "docker_sandbox":
            policy.error("sandbox_proposal_changed", "The sandbox Function version changed.", 409)
        from .sandbox_dependencies import dependency_preview

        preview = dependency_preview(saved["dependencies"])
        if preview["suspicious"] and value.get("confirm_suspicious_names") is not True:
            policy.error(
                "suspicious_dependency_confirmation_required",
                "Separately confirm the suspicious package spellings before any PyPI lookup.",
                403,
            )
        if not saved["dependencies"]:
            policy.error("sandbox_dependencies_empty", "This Function has no dependencies to prepare.")
        with self.transfer_lock:
            try:
                engine = pin_engine()
                info = engine.verify()
            except (DockerSourceError, OSError, ValueError, subprocess.SubprocessError):
                policy.error(
                    "docker_unavailable",
                    "Start Docker Desktop to choose the correct Linux dependency architecture.",
                    409,
                )
            from .sandbox_dependencies import resolve

            review = {
                "id": _review_id or new_id(),
                "solution_id": entity,
                "source_digest": saved["source_digest"],
                "dependencies": preview["install"],
                "dependency_preview": preview,
                "state": "review",
            }
            directory = self.dependencies / review["id"]
            validate("personal_id", review["id"])
            os.close(safe_directory(directory))
            prior = directory / "review.json"
            if prior.is_file():
                existing = json.loads(prior.read_text())
                if existing["source_digest"] != saved["source_digest"] or existing["solution_id"] != entity:
                    policy.error("sandbox_dependency_review_changed", "This dependency review has different code.", 409)
                return existing
            review["lock"] = resolve(
                preview["install"],
                directory,
                machine=info["Architecture"],
                python=self.python,
                operation_id=review["id"],
                aborted=_aborted,
                on_accepted=_on_accepted,
            )
            review["digest"] = digest(review)
            write_json(directory / "review.json", review)
            return review

    def confirm_dependencies(self, entity, value, *, _aborted=None):
        self.python._mutation()
        if (
            type(value) is not dict
            or set(value) != {"operation_id", "review_id", "review_digest", "consent"}
            or value["consent"] is not True
        ):
            policy.error("consent_required", "Confirm exact wheels, hashes and total download size.", 403)
        operation_id(value["operation_id"])
        review = self._dependency_review(value["review_id"])
        saved = self.python.functions.get(entity)
        if (
            review["digest"] != value["review_digest"]
            or review["solution_id"] != entity
            or saved["source_digest"] != review["source_digest"]
        ):
            policy.error("sandbox_proposal_changed", "The reviewed dependency proposal changed.", 409)
        with self.transfer_lock:
            from .sandbox_dependencies import transfer

            required = 2 * review["lock"]["total_bytes"]
            limits = self.limits()
            if shutil.disk_usage(self.dependencies).free < required + limits["disk_reserve_bytes"]:
                policy.error("storage_reserve", "Not enough disk space above the reserve for the reviewed wheels.", 409)
            transfer(review["lock"], self.dependencies / review["id"] / "wheels", aborted=_aborted)
            review["state"] = "ready"
            write_json(self.dependencies / review["id"] / "review.json", review)
        body = {
            k: saved[k]
            for k in ["source", "filename", "entrypoint", "name", "dependencies", "provenance", "side_effects"]
        }
        return self.python.save(
            {**body, "operation_id": value["operation_id"], "sandbox_profile": self.editable(saved["sandbox_profile"])},
            function_id=saved["function_id"],
            _dependency_review=review,
        )
