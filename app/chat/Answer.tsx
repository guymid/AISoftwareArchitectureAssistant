import { Fragment, type ReactNode } from "react";

/**
 * Small, dependency-free renderer for the subset of Markdown the model produces (paragraphs,
 * lists, headings, bold, inline code, fenced code) that turns citations like [2] or [1, 3] into
 * clickable chips. Citations are only recognised in prose, mirroring the backend validator.
 */
export function Answer({ text, onCite, maxCite }: { text: string; onCite: (n: number) => void; maxCite: number }) {
  const parts: ReactNode[] = [];
  const fence = /```(\w*)\n?([\s\S]*?)(?:```|$)/g;
  let pos = 0;
  let m: RegExpExecArray | null;
  let key = 0;
  while ((m = fence.exec(text))) {
    if (m.index > pos) parts.push(<Prose key={key++} text={text.slice(pos, m.index)} onCite={onCite} maxCite={maxCite} />);
    parts.push(
      <pre key={key++} className="my-2 overflow-x-auto rounded-md border border-line bg-foreground/5 p-3 font-mono text-[12.5px] leading-5">
        <code>{m[2].replace(/\n$/, "")}</code>
      </pre>,
    );
    pos = fence.lastIndex;
    if (m[0].length === 0) break;
  }
  if (pos < text.length) parts.push(<Prose key={key++} text={text.slice(pos)} onCite={onCite} maxCite={maxCite} />);
  return <div className="space-y-2 text-sm leading-6">{parts}</div>;
}

function Prose({ text, onCite, maxCite }: { text: string; onCite: (n: number) => void; maxCite: number }) {
  const blocks = text.split(/\n{2,}/).map((b) => b.trim()).filter(Boolean);
  return (
    <>
      {blocks.map((block, i) => {
        const lines = block.split("\n");
        const isList = lines.every((l) => /^\s*([-*]|\d+\.)\s+/.test(l));
        if (isList) {
          const ordered = /^\s*\d+\./.test(lines[0]);
          const items = lines.map((l, j) => (
            <li key={j}>
              <Inline text={l.replace(/^\s*([-*]|\d+\.)\s+/, "")} onCite={onCite} maxCite={maxCite} />
            </li>
          ));
          return ordered ? (
            <ol key={i} className="list-decimal space-y-1 pl-5">{items}</ol>
          ) : (
            <ul key={i} className="list-disc space-y-1 pl-5">{items}</ul>
          );
        }
        const heading = /^#{1,6}\s+(.*)$/.exec(block);
        if (heading && lines.length === 1) {
          return (
            <p key={i} className="font-semibold">
              <Inline text={heading[1]} onCite={onCite} maxCite={maxCite} />
            </p>
          );
        }
        return (
          <p key={i}>
            {lines.map((l, j) => (
              <Fragment key={j}>
                {j > 0 && <br />}
                <Inline text={l} onCite={onCite} maxCite={maxCite} />
              </Fragment>
            ))}
          </p>
        );
      })}
    </>
  );
}

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*|(?<![\w\]])\[\s*\d+(?:\s*,\s*\d+)*\s*\])/g;

function Inline({ text, onCite, maxCite }: { text: string; onCite: (n: number) => void; maxCite: number }) {
  const out: ReactNode[] = [];
  let pos = 0;
  let k = 0;
  for (const m of text.matchAll(INLINE)) {
    const tok = m[0];
    const at = m.index ?? 0;
    if (at > pos) out.push(text.slice(pos, at));
    if (tok.startsWith("`")) {
      out.push(
        <code key={k++} className="rounded bg-foreground/10 px-1 py-0.5 font-mono text-[12.5px]">
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (tok.startsWith("**")) {
      out.push(<strong key={k++}>{tok.slice(2, -2)}</strong>);
    } else {
      const nums = tok.slice(1, -1).split(",").map((n) => Number(n.trim()));
      out.push(
        <span key={k++} className="whitespace-nowrap">
          {nums.map((n) =>
            n >= 1 && n <= maxCite ? (
              <button
                key={n}
                onClick={() => onCite(n)}
                className="mx-0.5 inline-flex h-[18px] min-w-[18px] items-center justify-center rounded bg-accent/15 px-1 align-text-top text-[11px] font-semibold text-accent hover:bg-accent/30"
                title={`Source ${n}`}
              >
                {n}
              </button>
            ) : (
              <span key={n} className="text-muted">[{n}]</span>
            ),
          )}
        </span>,
      );
    }
    pos = at + tok.length;
  }
  if (pos < text.length) out.push(text.slice(pos));
  return <>{out}</>;
}
