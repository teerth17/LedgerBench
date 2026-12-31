import type { Metadata } from "next";
import { workspacePages } from "../../../components/workspace/pages";
import { SectionPlaceholder } from "../../../components/workspace/section-placeholder";

export const metadata: Metadata = { title: workspacePages.scenarios.title };

export default function ScenariosPage() {
  return <SectionPlaceholder section={workspacePages.scenarios} />;
}
