import { RepoList } from "./RepoList";

export default function ReposPage() {
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">Repositories</h1>
      <RepoList />
    </div>
  );
}
