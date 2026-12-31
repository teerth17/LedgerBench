import type { Metadata } from "next";
import { workspacePages } from "../../../components/workspace/pages";
import { SectionPlaceholder } from "../../../components/workspace/section-placeholder";

export const metadata: Metadata = { title: workspacePages.leaderboard.title };

export default function LeaderboardPage() {
  return <SectionPlaceholder section={workspacePages.leaderboard} />;
}
