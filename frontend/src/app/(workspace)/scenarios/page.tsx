import { connection } from "next/server";
import { CatalogUnavailable } from "../../../components/scenarios/catalog-unavailable";
import { loadCatalog } from "../../../components/scenarios/load-catalog";
import { ScenarioExplorer } from "../../../components/scenarios/scenario-explorer";

export default async function ScenariosPage() {
  await connection();
  const scenarios = await loadCatalog();
  return scenarios === null ? <CatalogUnavailable /> : <ScenarioExplorer scenarios={scenarios} />;
}
