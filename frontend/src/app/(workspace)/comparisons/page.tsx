import type { Metadata } from "next";
import { workspacePages } from "../../../components/workspace/pages";
import { SectionPlaceholder } from "../../../components/workspace/section-placeholder";

export const metadata: Metadata = { title: workspacePages.comparisons.title };

export default function ComparisonsPage() {
  return <SectionPlaceholder section={workspacePages.comparisons} />;
}
