"""Small, atomic JSON stores. Invalid files are preserved for recovery."""
import json
import logging
import os
from pathlib import Path
import tempfile

from .models import AppConfig, Scene, builtin_scenes
from .paths import legacy_data_directory, user_data_directory

LOGGER = logging.getLogger(__name__)


class Storage:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else user_data_directory()
        self.warnings = []
        self.protected = set()

    def migrate_legacy(self, source=None):
        source = Path(source) if source is not None else legacy_data_directory()
        if source.resolve() == self.directory.resolve():
            return []
        migrated = []
        for filename, decoder in (("config.json", AppConfig.from_dict), ("scenes.json", self._decode_scenes)):
            target, original = self.directory / filename, source / filename
            if target.exists() or not original.is_file():
                continue
            try:
                value = json.loads(original.read_text(encoding="utf-8-sig"))
                decoder(value)
                self._write(filename, value)
                migrated.append(filename)
                LOGGER.info("Migrated %s from %s (source preserved)", filename, source)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                LOGGER.warning("Migration failed for %s: %s", filename, error)
                self.warnings.append(f"No se pudo migrar {filename}. El original se conserva en {source}.")
        return migrated

    def _read(self, filename, fallback, decode):
        path = self.directory / filename
        if not path.exists():
            return fallback()
        try:
            return decode(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            LOGGER.warning("Cannot load %s: %s", path, error)
            self.warnings.append(f"No se pudo leer {filename}. Se usan valores iniciales; conservá o corregí el archivo.")
            self.protected.add(filename)
            return fallback()

    def _write(self, filename, value):
        if filename in self.protected:
            raise ValueError(f"{filename} es inválido. Renombralo o corregilo antes de guardar para no perder tus datos.")
        self.directory.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory,
                                             suffix=".tmp", delete=False) as handle:
                temp_path = Path(handle.name)
                json.dump(value, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.directory / filename)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def load_config(self):
        return self._read("config.json", AppConfig, AppConfig.from_dict)

    def save_config(self, config):
        # Preserve the old IP-only configuration once before learning identities.
        # This also gives an explicit rollback source for an older executable.
        original_path = self.directory / "config.json"
        backup_name = "config.before-device-identity.json"
        if ("config.json" not in self.protected and any(b.mac for b in config.bulbs)
                and original_path.exists() and not (self.directory / backup_name).exists()):
            original = json.loads(original_path.read_text(encoding="utf-8-sig"))
            previous = AppConfig.from_dict(original)
            if not any(b.mac for b in previous.bulbs):
                self._write(backup_name, original)
        self._write("config.json", config.to_dict())

    def load_scenes(self):
        return self._read("scenes.json", dict, self._decode_scenes)

    @staticmethod
    def _decode_scenes(value):
        if value["version"] != 1 or not isinstance(value["scenes"], list):
            raise ValueError("Archivo de escenas inválido.")
        scenes = [Scene.from_dict(scene) for scene in value["scenes"]]
        names = [scene.name.casefold() for scene in scenes]
        if len(names) != len(set(names)) or set(names) & {name.casefold() for name in builtin_scenes()}:
            raise ValueError("Nombres de escenas duplicados o reservados.")
        return {scene.name: scene for scene in scenes}

    def save_scenes(self, scenes):
        self._write("scenes.json", {"version": 1, "scenes": [scene.to_dict() for scene in scenes.values()]})
