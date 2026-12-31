import type { Metadata } from "next";
import { workspacePages } from "../../../components/workspace/pages";
import { SectionPlaceholder } from "../../../components/workspace/section-placeholder";

export const metadata: Metadata = { title: workspacePages.replays.title };

export default function ReplaysPage() {
  return <SectionPlaceholder section={workspacePages.replays} />;
}
