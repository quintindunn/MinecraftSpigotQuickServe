import json
from typing import TYPE_CHECKING, Callable

from QuickServeModuleLibrary.audit import AuditCreateInstance
from QuickServeModuleLibrary.decorators import page, action

from MCServerJar.util.get_bukkit import get_bukkit_context
from MCServerJar.manifest.version_manifest_parser import fetch_version_manifest
from MCServerJar.downloaders.SpigotDownloader import SpigotDownloader

import logging

from QuickServeModuleLibrary.process import ManagedProcess

if TYPE_CHECKING:
    from QuickServe.Audit.audit import AuditManager
    from QuickServe.Runtimes.runtime_manager import RuntimeManager
    from QuickServe.FileSystem.modules import BaseModule
    from QuickServe.contracts import PageResult
    from QuickServe.Driver.instance.base_instance import BaseInstance
    from QuickServe.Driver.networking.upnp.module_interface import PortInterface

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

        self.create_instance_audit_log = AuditCreateInstance(self, audit_manager)

    @staticmethod
    def get_ports(instance: "BaseInstance"):
        # TODO: Implement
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
        SpigotDownloader.download_server_jar_to(client=client, output_path=server_dir / "server.jar")

        with open(server_dir / "eula.txt", "w") as f:
            f.write("eula=true")

        return "about", 302,

