import { redirect } from "next/navigation";
import { workspacePages } from "../components/workspace/pages";

export default function Home() {
  redirect(workspacePages.overview.href);
}
