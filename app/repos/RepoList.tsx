"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { Badge, Card, ErrorNote, statusTone } from "@/app/_components/ui";
import { api } from "@/lib/api/client";
import { useAsync } from "@/lib/hooks";

export function RepoList() {
  const router = useRouter();
  const repos = useAsync(() => api.listRepos(), [], 4000);
  const [source, setSource] = useState("");
  const [branch, setBranch] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<Error>();

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(undefined);
    try {
      const res = await api.createRepo({ source, branch: branch || null });
      router.push(`/repos/${res.repo.id}`);
    } catch (e) {
      setErr(e as Error);
      setBusy(false);
    }
  }

  return (
    <>
      <Card title="Import">
        <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
          <label className="flex min-w-80 flex-1 flex-col gap-1 text-xs text-muted">
            Git URL (https) or local path
            <input
              required
              value={source}
              onChange={(e) => setSource(e.target.value)}
              placeholder="https://github.com/org/repo.git  or  C:\code\my-repo"
              className="rounded-md border border-line bg-background px-3 py-2 text-sm text-foreground"
            />
          </label>
          <label className="flex w-44 flex-col gap-1 text-xs text-muted">
            Branch (optional)
            <input
              value={branch}
              onChange={(e) => setBranch(e.target.value)}
              className="rounded-md border border-line bg-background px-3 py-2 text-sm text-foreground"
            />
          </label>
          <button disabled={busy} className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
            {busy ? "Importing…" : "Import & index"}
          </button>
        </form>
        <div className="mt-3">
          <ErrorNote error={err} />
        </div>
      </Card>

      <Card title="Indexed repositories">
        <ErrorNote error={repos.error} />
        {repos.data?.length === 0 && <p className="text-sm text-muted">No repositories yet.</p>}
        <ul className="divide-y divide-line">
          {repos.data?.map((r) => (
            <li key={r.id} className="flex items-center gap-4 py-3">
              <Link href={`/repos/${r.id}`} className="flex-1">
                <div className="font-medium">{r.name}</div>
                <div className="text-xs text-muted break-all">{r.source}</div>
              </Link>
              <Badge tone={statusTone(r.status)}>{r.status}</Badge>
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}
