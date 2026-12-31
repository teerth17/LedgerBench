export const workspacePages = {
  overview: { href: "/overview", title: "Overview" },
  scenarios: {
    href: "/scenarios",
    title: "Scenarios",
    feature: "Scenario catalog",
    description: "Browse scenario versions, objectives, and evaluation criteria.",
  },
  benchmarks: {
    href: "/benchmarks",
    title: "Benchmarks",
    feature: "Benchmark runs",
    description: "Configure benchmark runs and track the progress of trials and suites.",
  },
  replays: {
    href: "/replays",
    title: "Replays",
    feature: "Execution replay",
    description: "Inspect agent decisions, tool activity, and financial postings in order.",
  },
  comparisons: {
    href: "/comparisons",
    title: "Comparisons",
    feature: "Financial comparisons",
    description: "Compare realized loss and task outcomes across models and protection modes.",
  },
  leaderboard: {
    href: "/leaderboard",
    title: "Leaderboard",
    feature: "Published rankings",
    description: "Review published benchmark results and the settings used to produce them.",
  },
} as const;

export const workspaceSections = [
  workspacePages.scenarios,
  workspacePages.benchmarks,
  workspacePages.replays,
  workspacePages.comparisons,
  workspacePages.leaderboard,
] as const;

export const workspaceNavigation = [workspacePages.overview, ...workspaceSections];
export type WorkspaceSection = (typeof workspaceSections)[number];
