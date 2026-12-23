from requests import get
import requests

import json
import logging

from pathlib import Path
from typing import TYPE_CHECKING, Callable
import datetime

from QuickServe.Application.instances import InstanceManager
from QuickServeModuleLibrary.audit import AuditCreateInstance
from QuickServeModuleLibrary.decorators import page, action, on_upnp_state_change
from QuickServeModuleLibrary.process import ManagedProcess
from QuickServeModuleLibrary.simple_backups import SimpleBackup, BackupOptions
from QuickServeModuleLibrary.simple_controller import SimpleControllerProcessManager

from MCServerJar.util.get_bukkit import get_bukkit_context
from MCServerJar.manifest.version_manifest_parser import fetch_version_manifest
from MCServerJar.downloaders.SpigotDownloader import SpigotDownloader

from MinecraftSpigot.properties_parser import PropertiesParser

if TYPE_CHECKING:
    from QuickServe.Audit.audit import AuditManager
    from QuickServe.Runtimes.runtime_manager import RuntimeManager
    from QuickServe.FileSystem.modules import BaseModule
    from QuickServe.contracts import PageResult
    from QuickServe.Driver.instance.base_instance import BaseInstance
    from QuickServe.Driver.networking.upnp.module_interface import PortInterface
    get()
    requests.post()

logger = logging.getLogger(__name__)


class Module:
    NAME: str = "Minecraft Spigot"
    VERSION: str = "0.0.1"
    QUICKSERVE_VERSION: str = "0.3.0"
    DESCRIPTION: str = "Create a Minecraft Java Edition Spigot Server!"
    SUPPORTED_OPERATING_SYSTEMS: list[str] = ["Darwin", "Linux"]

    module: "BaseModule"

    def __init__(
        self,
        module: "BaseModule",
        runtime_manager: "RuntimeManager",
        audit_manager: "AuditManager",
        port_interface: "PortInterface",
    ):
        self.module: "BaseModule" = module
        self.runtime_manager: "RuntimeManager" = runtime_manager
        self.audit_manager: "AuditManager" = audit_manager
        self.port_interface: "PortInterface" = port_interface

        self.bukkit_context = get_bukkit_context()
        self.spigot_versions = list(self.bukkit_context.get("spigot", dict()).keys())
        self.version_manifest = fetch_version_manifest()

        self.simple_controller_process_manager = SimpleControllerProcessManager(
            self, audit_manager=audit_manager
        )

        self.backup = SimpleBackup(
            self,
            datetime.timedelta(minutes=25),
            options=BackupOptions(
                root_dir="server",
                backup_dir="backups",
                ignored_paths=["eula.txt", "logs/*", "world/session.lock"],
            ),
            pre_backup_fn=self.pre_backup,
            post_backup_fn=self.post_backup,
            max_stored_backups=250,
            max_total_backup_size=40 * 1024 * 1024 * 1024,
            audit_manager=audit_manager,
        )

        self.create_instance_audit_log = AuditCreateInstance(self, audit_manager)

    def execute_command(self, instance: "BaseInstance", args: list[str]) -> bool:
        process = self.simple_controller_process_manager.get_process(instance=instance)
        if process is None:
            logger.warning("No process for instance %s!", instance.uuid)
            return False
        for arg in args:
            if " " in arg:
                logger.warning("Space in argument!")
                return False

        command = " ".join(args) + "\n"
        process.write(command.encode())
        return True

    def pre_backup(self, instance: "BaseInstance"):
        proc = self.simple_controller_process_manager.get_process(instance)
        if proc and proc.is_alive():
            self.execute_command(
                instance=instance, args=["say", "Backing", "up", "server..."]
            )

    def post_backup(self, instance: "BaseInstance", file_path: Path):
        proc = self.simple_controller_process_manager.get_process(instance)
        if proc and proc.is_alive():
            self.execute_command(instance=instance, args=["say", "Backup", "complete!"])

    @staticmethod
    def get_ports(instance: "BaseInstance"):
        server_properties_location = (
            instance.working_directory() / "server" / "server.properties"
        )
        if not server_properties_location.exists():
            return []
        parser = PropertiesParser(server_properties_location.resolve())

        try:
            value = parser["server-port"].value
            if value == "":
                return []
            elif not value.isnumeric():
                return []
            return [int(value)]
        except KeyError:
            return []

    @page(page_name="about", instance_specific=False)
    def about(self, *args, **kwargs) -> PageResult:
        asset = self.module.get_resource_path("about.html")
        with open(asset, "r") as f:
            return f.read()

    @page(page_name="create", instance_specific=False)
    def create(self, *args, **kwargs) -> PageResult:
        asset = self.module.get_resource_path("create.html")
        with open(asset, "r") as f:
            return f.read(), {"versions": self.spigot_versions}

    @on_upnp_state_change
    def set_forwarding_rules(self, instance: "BaseInstance"):
        logger.info("Updating forwarding rules")
        proc = self.simple_controller_process_manager.get_process(instance)
        if instance.upnp_enabled and proc and proc.is_alive():
            for port in self.get_ports(instance=instance):
                self.port_interface.request_port(
                    instance=instance,
                    port=port,
                    description=f"Instance {instance.uuid}",
                )
        else:
            self.port_interface.free_instance(instance=instance)

    def _load_backwards_compatability(self, instance: "BaseInstance"):  # noqa
        migrations: list[Callable[["BaseInstance"], None]] = []

        for migration in migrations:
            migration(instance)

    @staticmethod
    def get_configuration(instance: "BaseInstance"):
        cwd = instance.working_directory()
        configuration_path = cwd / "configuration.json"

        with configuration_path.open("r") as f:
            return json.load(f)

    def build_process(
        self,
        instance: "BaseInstance",
        send_callback: Callable,
    ):
        self._load_backwards_compatability(instance=instance)

        configuration = self.get_configuration(instance=instance)

        java_executable = self.runtime_manager.get_java_executable(
            configuration.get("jre-version", 8), "jre"
        )

        command = [
            java_executable,
            f"-Xmx{configuration.get('xmx')}",
            f"-Xms{configuration.get('xms')}",
            "-jar",
            "./server.jar",
            "nogui",
        ]

        process = ManagedProcess(
            command=command,
            base_module=self.module,
            root_dir=instance.working_directory() / "server",
            history_buffer_flush_interval=20,
            custom_stop_command="stop",
            on_start=lambda: self.set_forwarding_rules(instance=instance),
            on_stop=lambda: self.set_forwarding_rules(instance=instance),
        )
        process.on_stderr(send_callback)
        process.on_stdout(send_callback)

        self.backup.submit_instance(instance=instance)
        return process

    def on_message(self, msg: str, instance: "BaseInstance", user: "UserModel") -> None:
        self.simple_controller_process_manager.on_message(
            msg=msg, instance=instance, user=user
        )

    @page(page_name="start", instance_specific=True)
    def start(self, instance: "BaseInstance", send_callback: Callable) -> PageResult:
        asset = self.module.get_resource_path("start.html")

        if not self.simple_controller_process_manager.has_instance(instance=instance):
            self.simple_controller_process_manager.register(
                instance=instance,
                process=self.build_process(
                    instance=instance, send_callback=send_callback
                ),
            )
        with open(asset, "r") as f:
            return f.read()

    @action
    def install(self, instances: "InstanceManager", **kwargs):
        """
        Installation action
        :param instances: InstanceManager reference, used for record insertion
        :param kwargs: Required Kwargs:
        - minecraft-version: A valid Minecraft version, listed in Minecraft version manifest v2
        (https://piston-meta.mojang.com/mc/game/version_manifest_v2.json)
        - instance-name: The name of the instance being created.
        :return: The routing to the 'about' page, response code 302.
        """
        assert "minecraft-version" in kwargs
        assert "instance-name" in kwargs

        minecraft_version = kwargs["minecraft-version"]
        instance_name = kwargs["instance-name"]

        logger.info(
            f"Installing new minecraft-spigot instance with version {minecraft_version} with name {instance_name}"
        )

        client_manifest = self.version_manifest.versions.get(minecraft_version, None)
        if not client_manifest:
            raise ValueError("Invalid version!")
        client = client_manifest.get_client()

        java_major = client.javaVersion.major_version
        instance = instances.new_instance(
            module_name=self.NAME, instance_name=instance_name
        )
        self.create_instance_audit_log.log(instance)

        cwd = instance.working_directory()

        with open(cwd / "configuration.json", "w") as f:
            json.dump(
                {
                    "jre-version": java_major,
                    "minecraft-version": minecraft_version,
                    "xms": "4G",
                    "xmx": "4G",
                },
                f,
            )

        server_dir = cwd / "server"
        self.module.workspace.ensure_directory(server_dir)
        SpigotDownloader.download_server_jar_to(
            client=client, output_path=server_dir / "server.jar"
        )

        with open(server_dir / "eula.txt", "w") as f:
            f.write("eula=true")

        return (
            "about",
            302,
        )

    @page(page_name="file manager", instance_specific=True)
    def filesystem(self, instance: "BaseInstance", *args, **kwargs):
        asset = self.module.get_resource_path("filesystem.html")

        with open(asset, "r") as f:
            return f.read(), dict()
