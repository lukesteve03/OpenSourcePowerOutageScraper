from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from core.registry.base_collectors.cloud_coop_base import BaseCloudCoopClient
from core.registry.base_collectors.datacapable_county_base import BaseDataCapableCountyClient
from core.registry.base_collectors.esri_base import BaseEsriClient
from core.registry.base_collectors.kubra_base import BaseKubraClient
from core.registry.base_collectors.kubra_v2_base import BaseKubraV2Client
from core.registry.base_collectors.outageeventjson_base import BaseOutageEventJsonClient
from core.registry.base_collectors.pacificorp_list_base import BasePacifiCorpListClient
from core.registry.base_collectors.d_string_events_base import DStringEventsClient
from core.registry.base_collectors.datacapable_v2_events_base import BaseDataCapableV2EventsClient
from core.registry.base_collectors.sienatech_base import SienaTechBaseClient
from core.registry.base_collectors.outageentry_base import OutageEntryBaseClient
from core.registry.base_collectors.omswebmap_base import BaseOmsWebMapMobileClient
from core.registry.base_collectors.pop_base import BasePopClient
from core.registry.base_collectors.gwt_rpc_base import BaseGwtRpcClient


from core.registry.collectors.kub_TN import KUBVendorJsonClient
from core.registry.collectors.rie_RI import RiEnergyRIClient
from core.registry.collectors.epb_TN_GA import EpbChattanoogaClient
from core.registry.collectors.mlgw_TN import MlgwTNClient
from core.registry.collectors.heco_HI import HecoOutageClient
from core.registry.collectors.srp_AZ import SaltRiverProjectClient
from core.registry.collectors.idaho_power import IdahoPowerClient
from core.registry.collectors.pse_wa import PSEOutageClient
from core.registry.collectors.outagewatch_midamerican import MidAmericanOutageWatchClient
from core.registry.collectors.centerpoint import CenterPointEnergyClient
from core.registry.collectors.coned import ConEdisonClient
from core.registry.collectors.duke_energy import DukeEnergyClient, DUKE_JURISDICTIONS
from core.registry.collectors.eversource_ct import EversourceCTClient
from core.registry.collectors.eversource_ma import EversourceMAClient
from core.registry.collectors.eversource_nh import EversourceNHClient
from core.registry.collectors.fpl import FPLClient
from core.registry.collectors.nvenergy import NvEnergyClient
from core.registry.collectors.ppl_pa import PPLElectricPAClient
from core.registry.collectors.sce import SouthernCaliforniaEdisonClient
from core.registry.collectors.sdge import SanDiegoGasElectricClient
from core.registry.collectors.gmp_vt import GreenMountainPowerVTClient

VALID_BACKENDS = {
    "duke",
    "fpl",
    "kubra",
    "kubra_v2",
    "esri",
    "cloud_coop",
    "vendor_json",
    "datacapable",
    "outageeventjson",
    "pacificorp",
    "dstring",
    "datacapable_v2",
    "sienatech",
    "outageentry",
    "omswebmap",
    "pop",
    "gwt_rpc"
}

def _cfg_base() -> str:
    # In container, these resolve to /app/config/...
    return os.environ.get("SOURCES_CONFIG_DIR", "./config/sources_config")


def _meta_base() -> str:
    return os.environ.get("METADATA_CONFIG_DIR", "./config/metadata")


@dataclass(frozen=True)
class RunnerConfig:
    schema_version: str = "1.0.0"

    # Sources config files
    kubra_config_path: str = f"{_cfg_base()}/kubra_sources.json"
    kubra_v2_config_path: str = f"{_cfg_base()}/kubra_v2_sources.json"
    esri_config_path: str = f"{_cfg_base()}/esri_sources.json"
    cloud_coop_config_path: str = f"{_cfg_base()}/cloud_coop_sources.json"
    datacapable_config_path: str = f"{_cfg_base()}/datacapable_sources.json"
    datacapable_v2_config_path: str = f"{_cfg_base()}/datacapable_v2_sources.json"
    outageeventjson_config_path: str = f"{_cfg_base()}/outageeventjson_sources.json"
    pacificorp_config_path: str = f"{_cfg_base()}/pacificorp_sources.json"
    dstring_config_path: str = f"{_cfg_base()}/dstring_sources.json"
    #sienatech_config_path: str = f"{_cfg_base()}/sienatech_sources.json"
    outageentry_config_path: str = f"{_cfg_base()}/outageentry_sources.json"
    omswebmap_config_path: str = f"{_cfg_base()}/omswebmap_sources.json"
    pop_config_path: str = f"{_cfg_base()}/pop_sources.json"
    gwt_rpc_config_path: str = f"{_cfg_base()}/gwt_rpc_sources.json"
    

    # Metadata
    missing_customers_served_config_path: str = f"{_meta_base()}/missing_customers_served.json"
    multi_state_ratios_config_path: str = f"{_meta_base()}/multi_state_ratios.json"



class RunnerRegistry:
    def __init__(self, cfg: RunnerConfig | None = None):
        self.cfg = cfg or RunnerConfig()
        self.registry: Dict[str, Callable[[], Dict[str, Any]]] = {}
        self.backend_by_client: Dict[str, str] = {}
        self._build_registry()

    @staticmethod
    def _load_json_list(path: str) -> List[Dict[str, Any]]:
        try:
            data = json.loads(open(path, "r", encoding="utf-8").read())
            return data if isinstance(data, list) else []
        except FileNotFoundError:
            return []
        except Exception:
            return []

    def load_kubra_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.kubra_config_path)

    def load_esri_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.esri_config_path)
    
    def load_omswebmap_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.omswebmap_config_path)
    
    def load_pop_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.pop_config_path)

    def load_kubra_v2_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.kubra_v2_config_path)

    def load_cloud_coop_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.cloud_coop_config_path)

    def load_datacapable_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.datacapable_config_path)
    
    def load_datacapable_v2_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.datacapable_v2_config_path)
    
    def load_outageeventjson_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.outageeventjson_config_path)

    def load_pacificorp_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.pacificorp_config_path)
    
    def load_dstring_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.dstring_config_path)
    
    def load_outageentry_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.outageentry_config_path)
    
    def load_gwt_rpc_configs(self) -> List[Dict[str, Any]]:
        return self._load_json_list(self.cfg.gwt_rpc_config_path)
    
    #def load_sienatech_configs(self) -> List[Dict[str, Any]]:
    #    return self._load_json_list(self.cfg.sienatech_config_path)
    # --- fetcher builders ---
    @staticmethod
    def make_datacapable_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseDataCapableCountyClient(
                utility_name=entry["utility"],
                region=entry["region"],
                service_url=entry["service_url"],
                field_map=entry.get("field_map"),
                timeout_s=int(entry.get("timeout_s", 15)),
                events_esri=entry.get("events_esri"),
            )
            return client.fetch_formatted()

        return _fetch
    
    @staticmethod
    def make_datacapable_v2_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseDataCapableV2EventsClient(
                utility_name=entry["utility"],
                region=entry["region"],
                service_url=entry["service_url"]
            )
            return client.fetch_formatted()

        return _fetch
    
    @staticmethod
    def make_omswebmap_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseOmsWebMapMobileClient(
                utility_name=entry["utility"],
                region=entry["region"],
                data_url=entry["data_url"]
            )
            return client.fetch_formatted()

        return _fetch
    
    @staticmethod
    def make_pop_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BasePopClient(
                utility=entry["utility"],
                region=entry["region"],
                base_url=entry["base_url"]
            )
            return client.fetch_formatted()
        return _fetch
    
    @staticmethod
    def make_pacificorp_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BasePacifiCorpListClient(
                utility_name=entry["utility"],
                region=entry["region"],
                data_url=entry["data_url"],
                state_code=entry.get("state"),
            )
            return client.fetch_formatted()
        return _fetch
    
    @staticmethod
    def make_gwt_rpc_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseGwtRpcClient(
                utility_name=entry["utility"],
                region=entry["region"],
                cfg=entry
            )
            return client.fetch_formatted()
        return _fetch  
    
    @staticmethod
    def make_outageentry_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = OutageEntryBaseClient(
                utility=entry["utility"],
                region=entry["region"],
                client_name=entry["client_name"],
            )
            return client.fetch_formatted()
        return _fetch 
    
    #@staticmethod
    #def make_sienatech_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
    #    def _fetch() -> Dict[str, Any]:
    #        client = SienaTechBaseClient(
    #            utility=entry["utility"],
    #            region=entry["region"],
    #            data_url=entry["data_url"],
    #        )
    #        return client.fetch_formatted()

        return _fetch
    @staticmethod
    def make_outageeventjson_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseOutageEventJsonClient(
                utility_name=entry["utility"],
                region=entry["region"],
                data_url=entry["data_url"],
                state_code=entry.get("state"),
            )
            return client.fetch_formatted()

        return _fetch

    @staticmethod
    def make_kubra_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseKubraClient(
                instance_id=entry["instance_id"],
                view_id=entry["view_id"],
                utility_name=entry["utility"],
                region=entry["region"],
                summary_index=entry.get("summary_index", 1),
                thematic_index=entry.get("thematic_index"),
                totals_index=entry.get("totals_index"),
            )
            return client.fetch_formatted()

        return _fetch

    @staticmethod
    def make_kubra_v2_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseKubraV2Client(
                outages_summary_url=entry["outagesSummary_json"],
                outages_url=entry["outages_json"],
                utility_name=entry["utility"],
                region=entry["region"],
                boundaries_url=entry.get("boundaries_json"),
                timeout_s=int(entry.get("timeout_s", 15)),
                verify_ssl=entry.get("verify_ssl", True)
            )
            return client.fetch_formatted()

        return _fetch

    @staticmethod
    def make_esri_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseEsriClient(
                service_url=entry["service_url"],
                layer_id=entry["layer_id"],
                utility_name=entry["utility"],
                region=entry["region"],
                where=entry.get("where", "1=1"),
                out_fields=entry.get("out_fields", "*"),
                return_geometry=bool(entry.get("return_geometry", False)),
                field_map=entry.get("field_map"),
            )
            return client.fetch_formatted()

        return _fetch

    @staticmethod
    def make_cloud_coop_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = BaseCloudCoopClient(
                summary_url=entry["json"],
                utility_name=entry["utility"],
                region=entry["region"],
            )
            return client.fetch_formatted()

        return _fetch
    

    @staticmethod
    def make_dstring_fetcher(entry: Dict[str, Any]) -> Callable[[], Dict[str, Any]]:
        def _fetch() -> Dict[str, Any]:
            client = DStringEventsClient(
            utility=entry["utility"],
            region=entry["region"],
            data_url=entry["data_url"],
            field_map=entry["field_map"],
            source_type=f'{entry["id"]}_d_string_events',
            state=entry.get("state"),
            status_exclude=entry.get("status_exclude"),
        )
            return client.fetch_formatted()

        return _fetch

    # -----------------------------
    # Registry
    # -----------------------------
    def _build_registry(self) -> None:
        reg: Dict[str, Callable[[], Dict[str, Any]]] = {}
        backend_by: Dict[str, str] = {}

        # Duke (hardcoded jurisdictions)
        for j in DUKE_JURISDICTIONS:
            cid = f"duke_{j}"
            reg[cid] = (lambda j=j: DukeEnergyClient(j).fetch_formatted())
            backend_by[cid] = "duke"

        # Data-capable county ESRI
        for entry in self.load_datacapable_configs():
            cid = entry["id"]
            reg[cid] = self.make_datacapable_fetcher(entry)
            backend_by[cid] = "datacapable"
        for entry in self.load_datacapable_v2_configs():
            cid = entry["id"]
            reg[cid] = self.make_datacapable_v2_fetcher(entry)
            backend_by[cid] = "datacapable_v2"
        for entry in self.load_gwt_rpc_configs():
            cid = entry["id"]
            reg[cid] = self.make_gwt_rpc_fetcher(entry)
            backend_by[cid] = "gwt_rpc"

        for entry in self.load_omswebmap_configs():
            cid = entry["id"]
            reg[cid] = self.make_omswebmap_fetcher(entry)
            backend_by[cid] = "omswebmap"

        for entry in self.load_pop_configs():
            cid = entry["id"]
            reg[cid] = self.make_pop_fetcher(entry)
            backend_by[cid] = "pop"

        # OutageEventJson
        for entry in self.load_outageeventjson_configs():
            cid = entry["id"]
            reg[cid] = self.make_outageeventjson_fetcher(entry)
            backend_by[cid] = "outageeventjson"

        for entry in self.load_outageentry_configs():
            cid = entry["id"]
            reg[cid] = self.make_outageentry_fetcher(entry)
            backend_by[cid] = "outageentry"

        # PacifiCorp list
        for entry in self.load_pacificorp_configs():
            cid = entry["id"]
            reg[cid] = self.make_pacificorp_fetcher(entry)
            backend_by[cid] = "pacificorp"

        for entry in self.load_dstring_configs():
            cid = entry["id"]
            reg[cid] = self.make_dstring_fetcher(entry)
            backend_by[cid] = "dstring"

        #for entry in self.load_sienatech_configs():
        #    cid = entry["id"]
        #    reg[cid] = self.make_sienatech_fetcher(entry)
        #    backend_by[cid] = "sienatech"
        # Vendor / custom clients
        reg["fpl_FL"] = lambda: FPLClient().fetch_formatted()
        backend_by["fpl_FL"] = "fpl"

        reg["epb_TN_GA"] = lambda: EpbChattanoogaClient().fetch_formatted()
        backend_by["epb_TN_GA"] = "vendor_json"

        reg["coned_NY"] = lambda: ConEdisonClient().fetch_formatted()
        backend_by["coned_NY"] = "vendor_json"

        reg["sce_CA"] = lambda: SouthernCaliforniaEdisonClient().fetch_formatted()
        backend_by["sce_CA"] = "esri"

        reg["eversource_NH"] = lambda: EversourceNHClient().fetch_formatted()
        backend_by["eversource_NH"] = "vendor_json"

        reg["srp_AZ"] = lambda: SaltRiverProjectClient().fetch_formatted()
        backend_by["srp_AZ"] = "vendor_json"

        reg["rie_RI"] = lambda: RiEnergyRIClient().fetch_formatted()
        backend_by["rie_RI"] = "vendor_json"

        reg["eversource_CT"] = lambda: EversourceCTClient().fetch_formatted()
        backend_by["eversource_CT"] = "vendor_json"

        reg["kub_TN"] = lambda: KUBVendorJsonClient().fetch_formatted()
        backend_by["kub_TN"] = "vendor_json"


        # Hawaiian Electric family (Bearer auth; company param selects map)
        reg["heco_OAHU"] = lambda: HecoOutageClient(
            company="HECO",
            region="HI",
            utility="Hawaiian Electric (Oahu)",
        ).fetch_formatted()
        backend_by["heco_OAHU"] = "vendor_json"

        reg["heco_MAUI"] = lambda: HecoOutageClient(
            company="MECO",
            region="HI",
            utility="Maui Electric",
        ).fetch_formatted()
        backend_by["heco_MAUI"] = "vendor_json"

        reg["heco_HAWAII"] = lambda: HecoOutageClient(
            company="HELCO",
            region="HI",
            utility="Hawaii Electric Light",
        ).fetch_formatted()
        backend_by["heco_HAWAII"] = "vendor_json"


        reg["eversource_MA"] = lambda: EversourceMAClient().fetch_formatted()
        backend_by["eversource_MA"] = "vendor_json"

        reg["centerpoint_TX"] = lambda: CenterPointEnergyClient(region="TX").fetch_formatted()
        backend_by["centerpoint_TX"] = "vendor_json"

        reg["mlgw_TN"] = lambda: MlgwTNClient().fetch_formatted()
        backend_by["mlgw_TN"] = "vendor_json"

        reg["centerpoint_IN"] = lambda: CenterPointEnergyClient(region="IN").fetch_formatted()
        backend_by["centerpoint_IN"] = "vendor_json"

        reg["ppl_PA"] = lambda: PPLElectricPAClient().fetch_formatted()
        backend_by["ppl_PA"] = "vendor_json"

        reg["sdge_CA"] = lambda: SanDiegoGasElectricClient().fetch_formatted()
        backend_by["sdge_CA"] = "vendor_json"

        reg["nvenergy_NV"] = lambda: NvEnergyClient().fetch_formatted()
        backend_by["nvenergy_NV"] = "vendor_json"

        reg["ipc_ID_OR"] = lambda: IdahoPowerClient().fetch_formatted()
        backend_by["ipc_ID_OR"] = "vendor_json"


        reg["pse_WA"] = lambda: PSEOutageClient().fetch_formatted()
        backend_by["pse_WA"] = "vendor_json"

        reg["gmp_VT"] = lambda: GreenMountainPowerVTClient().fetch_formatted()
        backend_by["gmp_VT"] = "vendor_json"
        reg["mae_IA_SD_IL"] = lambda: MidAmericanOutageWatchClient().fetch_formatted()
        backend_by["mae_IA_SD_IL"] = "vendor_json"
        # Kubra
        for entry in self.load_kubra_configs():
            cid = entry["id"]
            reg[cid] = self.make_kubra_fetcher(entry)
            backend_by[cid] = "kubra"

        # Kubra v2
        for entry in self.load_kubra_v2_configs():
            cid = entry["id"]
            reg[cid] = self.make_kubra_v2_fetcher(entry)
            backend_by[cid] = "kubra_v2"

        # ESRI
        for entry in self.load_esri_configs():
            cid = entry["id"]
            reg[cid] = self.make_esri_fetcher(entry)
            backend_by[cid] = "esri"

        # Cloud coop
        for entry in self.load_cloud_coop_configs():
            cid = entry["id"]
            reg[cid] = self.make_cloud_coop_fetcher(entry)
            backend_by[cid] = "cloud_coop"

        self.registry = reg
        self.backend_by_client = backend_by

    def rebuild_registry(self) -> None:
        self._build_registry()

    def list_clients(self, *, backend: Optional[str] = None) -> List[str]:
        if backend is None:
            return sorted(self.registry.keys())
        return sorted([cid for cid, b in self.backend_by_client.items() if b == backend])
