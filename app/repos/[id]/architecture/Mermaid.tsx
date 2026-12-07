"use client";

import { useEffect, useId, useState } from "react";

type Result = { code: string; svg?: string; error?: string };

/** Renders Mermaid code in the browser. The backend already validated the structure; this runs
 * `mermaid.parse()` before rendering and shows the source with the error instead of a broken SVG. */
export function Mermaid({ code }: { code: string }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const [result, setResult] = useState<Result>({ code: "" });
  const [showCode, setShowCode] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const mermaid = (await import("mermaid")).default;
      const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
      // securityLevel strict: labels are text, never HTML (the labels come from repository content)
      mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "default" });
      try {
        await mermaid.parse(code);
        const { svg } = await mermaid.render(`mmd${id}${Date.now()}`, code);
        if (!cancelled) setResult({ code, svg });
      } catch (e) {
        if (!cancelled) setResult({ code, error: e instanceof Error ? e.message : String(e) });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [code, id]);

  const current = result.code === code ? result : { code };
  return (
    <div className="space-y-2">
      {current.error && (
        <p className="rounded-md bg-bad/10 px-3 py-2 text-xs text-bad">Diagram did not parse: {current.error}</p>
      )}
      {current.svg ? (
        // mermaid output with securityLevel "strict" (sanitised by mermaid's DOMPurify)
        <div className="overflow-x-auto [&_svg]:mx-auto [&_svg]:h-auto [&_svg]:max-w-full" dangerouslySetInnerHTML={{ __html: current.svg }} />
      ) : (
        !current.error && <p className="text-sm text-muted">Rendering diagram…</p>
      )}
      <button onClick={() => setShowCode(!showCode)} className="text-xs text-muted hover:text-foreground print:hidden">
        {showCode || current.error ? "▾" : "▸"} Mermaid source
      </button>
      {(showCode || current.error) && (
        <pre className="max-h-80 overflow-auto rounded-md bg-foreground/5 p-3 font-mono text-xs">{code}</pre>
      )}
    </div>
  );
}
