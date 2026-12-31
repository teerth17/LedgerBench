import type { Metadata } from "next";
import { workspacePages } from "../../../components/workspace/pages";
import { SectionPlaceholder } from "../../../components/workspace/section-placeholder";

export const metadata: Metadata = { title: workspacePages.benchmarks.title };

export default function BenchmarksPage() {
  return <SectionPlaceholder section={workspacePages.benchmarks} />;
}
