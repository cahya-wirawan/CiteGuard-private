import { BookText } from "lucide-react";
import { useId, useRef, useState } from "react";

import type { LoadedBibliography } from "@/corpus/bibliography";
import { MAX_BIB_BYTES, parseBibtex } from "@/corpus/bibtex";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { FormError } from "@/pages/LoginPage";

function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error ?? new Error("unreadable"));
    reader.readAsText(file);
  });
}

const countEntries = (count: number) => `${count} ${count === 1 ? "entry" : "entries"}`;

/** Loads the thesis's .bib into this browser. It is never uploaded (TDD §7.1). */
export function BibliographyCard({
  bibliography,
  missing,
  onLoad,
}: {
  bibliography: LoadedBibliography | null;
  missing: number;
  onLoad: (bibliography: LoadedBibliography | null) => void;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);

  const read = async (file: File | undefined) => {
    if (input.current) input.current.value = "";
    if (!file) return;
    if (file.size > MAX_BIB_BYTES) {
      setError("This .bib is larger than 5 MB.");
      return;
    }
    let text: string;
    try {
      text = await readText(file);
    } catch {
      setError("This file could not be read.");
      return;
    }
    const entries = parseBibtex(text);
    if (entries.length === 0) {
      setError("No BibTeX entries were found in this file.");
      return;
    }
    setError(null);
    onLoad({ fileName: file.name, loadedAt: new Date().toISOString(), entries });
  };

  return (
    <Card className="h-fit">
      <CardHeader>
        <CardTitle>
          <h2>Bibliography</h2>
        </CardTitle>
        <CardDescription>
          Load your thesis's .bib to see which references still need a PDF. It is read in this
          browser only and never uploaded: audits read the .bib in your thesis repository.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-3">
        <FormError message={error} />
        {bibliography && (
          <p className="flex items-start gap-2 text-sm" role="status">
            <BookText className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
            <span>
              <span className="font-mono">{bibliography.fileName}</span>:{" "}
              {countEntries(bibliography.entries.length)},{" "}
              {missing} without a PDF
            </span>
          </p>
        )}
        <input
          ref={input}
          id={`${id}-bib`}
          type="file"
          accept=".bib,text/x-bibtex,application/x-bibtex"
          className="sr-only"
          tabIndex={-1}
          aria-hidden
          onChange={(event) => void read(event.target.files?.[0])}
        />
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => input.current?.click()}>
            {bibliography ? "Load another .bib" : "Load .bib"}
          </Button>
          {bibliography && (
            <Button variant="ghost" onClick={() => onLoad(null)}>
              Forget it
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
