import { FileUp, Upload } from "lucide-react";
import { type DragEvent, type FormEvent, useEffect, useId, useRef, useState } from "react";

import type { BibEntry } from "@/corpus/bibtex";
import { matchEntry } from "@/corpus/bibliography";
import { useUploadPaper } from "@/corpus/queries";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, describeError } from "@/lib/api";
import { cn } from "@/lib/utils";
import { FormError } from "@/pages/LoginPage";

// The rules of POST /projects/{id}/papers (TDD §7.1).
const CITE_KEY = /^[A-Za-z0-9_\-:.+/]+$/;

/** A request to start an upload for one .bib entry ("Add PDF" in the missing list). */
export interface Preset {
  entry: BibEntry;
  nonce: number;
}

const isPdf = (file: File) => file.type === "application/pdf" || /\.pdf$/i.test(file.name);

function uploadError(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "unsupported_media_type":
      case "not_a_pdf":
        return "This file is not a PDF. Only PDF files can be indexed.";
      case "pdf_too_large":
      case "body_too_large":
        return error.detail ?? "The PDF is larger than the server accepts.";
      case "broker_unavailable":
        return "The ingestion queue is not available, so nothing was stored. Try again in a moment.";
    }
  }
  return describeError(error);
}

const formatSize = (bytes: number) =>
  bytes >= 1024 * 1024
    ? `${(bytes / (1024 * 1024)).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} kB`;

export function UploadForm({
  projectId,
  candidates,
  entries,
  preset,
}: {
  projectId: string;
  /** The .bib entries without a PDF yet: suggested keys and matches for a dropped file. */
  candidates: BibEntry[];
  /** Every .bib entry, to fill in the metadata of a typed key. */
  entries: BibEntry[];
  preset: Preset | null;
}) {
  const id = useId();
  const upload = useUploadPaper(projectId);
  const input = useRef<HTMLInputElement>(null);
  const dropZone = useRef<HTMLButtonElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [citeKey, setCiteKey] = useState("");
  const [title, setTitle] = useState("");
  const [year, setYear] = useState("");
  const [doi, setDoi] = useState("");
  // Metadata the author typed is never replaced by the .bib's.
  const [edited, setEdited] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const fillFrom = (entry: BibEntry | undefined, force = false) => {
    if (!entry || (edited && !force)) return;
    setTitle(entry.title ?? "");
    setYear(entry.year ? String(entry.year) : "");
    setDoi(entry.doi ?? "");
    if (force) setEdited(false);
  };

  useEffect(() => {
    if (!preset) return;
    setCiteKey(preset.entry.key);
    fillFrom(preset.entry, true);
    setDone(null);
    dropZone.current?.focus();
    // Only a new preset (its nonce) applies it.
  }, [preset?.nonce]);

  const choose = (files: FileList | null) => {
    setDone(null);
    upload.reset();
    const chosen = files?.[0];
    if (!chosen) return;
    if (!isPdf(chosen)) {
      setLocalError("This file is not a PDF. Only PDF files can be indexed.");
      return;
    }
    setLocalError(files.length > 1 ? "One PDF at a time: the first one was taken." : null);
    setFile(chosen);
    if (!citeKey) {
      const match = matchEntry(chosen.name, candidates);
      if (match) {
        setCiteKey(match.key);
        fillFrom(match);
      }
    }
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    choose(event.dataTransfer.files);
  };

  const changeKey = (value: string) => {
    setCiteKey(value);
    fillFrom(entries.find((entry) => entry.key === value.trim()));
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setDone(null);
    const key = citeKey.trim();
    const yearNumber = year.trim() ? Number(year.trim()) : undefined;
    if (!file) return setLocalError("Choose a PDF first.");
    if (!key) return setLocalError("Give the paper its cite key from the .bib.");
    if (!CITE_KEY.test(key) || key.length > 200) {
      return setLocalError("A cite key has no spaces and only letters, digits and _-:.+/");
    }
    if (yearNumber !== undefined && !(Number.isInteger(yearNumber) && yearNumber >= 1000 && yearNumber <= 9999)) {
      return setLocalError("The year has four digits.");
    }
    setLocalError(null);
    upload.mutate(
      { file, citeKey: key, title: title.trim(), year: yearNumber, doi: doi.trim() },
      {
        onSuccess: (paper) => {
          setDone(`${paper.cite_key} was uploaded. The list shows its indexing.`);
          setFile(null);
          setCiteKey("");
          setTitle("");
          setYear("");
          setDoi("");
          setEdited(false);
          if (input.current) input.current.value = "";
        },
      },
    );
  };

  const error = localError ?? (upload.error ? uploadError(upload.error) : null);
  const metadata = (setter: (value: string) => void) => (value: string) => {
    setter(value);
    setEdited(true);
  };

  return (
    <Card className="h-fit">
      <CardHeader>
        <CardTitle>
          <h2>Add a paper</h2>
        </CardTitle>
        <CardDescription>A PDF for one entry of your thesis's .bib.</CardDescription>
      </CardHeader>
      <CardContent>
        <form className="grid gap-4" onSubmit={submit} noValidate>
          <FormError message={error} />
          {done && (
            <p role="status" className="rounded-md bg-status-supported-soft px-3 py-2 text-sm text-status-supported">
              {done}
            </p>
          )}
          <input
            ref={input}
            id={`${id}-file`}
            type="file"
            accept="application/pdf,.pdf"
            className="sr-only"
            tabIndex={-1}
            aria-hidden
            onChange={(event) => choose(event.target.files)}
          />
          <button
            ref={dropZone}
            type="button"
            onClick={() => input.current?.click()}
            onDragOver={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            aria-describedby={`${id}-file-hint`}
            className={cn(
              "grid place-items-center gap-1.5 rounded-lg border-2 border-dashed px-4 py-6 text-center text-sm transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50",
              dragging ? "border-primary bg-accent" : "border-input hover:bg-accent/60",
            )}
          >
            <FileUp className="size-5 text-muted-foreground" aria-hidden />
            {file ? (
              <>
                <span className="max-w-full truncate font-medium">{file.name}</span>
                <span className="text-xs text-muted-foreground">
                  {formatSize(file.size)} · choose another
                </span>
              </>
            ) : (
              <>
                <span className="font-medium">Drop a PDF here</span>
                <span className="text-xs text-muted-foreground">or choose a file</span>
              </>
            )}
          </button>
          <p id={`${id}-file-hint`} className="sr-only">
            Opens the file picker. A PDF can also be dropped on this area.
          </p>
          <div className="grid gap-2">
            <Label htmlFor={`${id}-key`}>Cite key</Label>
            <Input
              id={`${id}-key`}
              className="font-mono"
              list={candidates.length ? `${id}-keys` : undefined}
              autoComplete="off"
              spellCheck={false}
              value={citeKey}
              onChange={(event) => changeKey(event.target.value)}
              placeholder="as in your .bib"
            />
            {candidates.length > 0 && (
              <datalist id={`${id}-keys`}>
                {candidates.map((entry) => (
                  <option key={entry.key} value={entry.key}>
                    {entry.title}
                  </option>
                ))}
              </datalist>
            )}
          </div>
          <div className="grid gap-2">
            <Label htmlFor={`${id}-title`}>Title</Label>
            <Input id={`${id}-title`} maxLength={1000} value={title} onChange={(event) => metadata(setTitle)(event.target.value)} />
          </div>
          <div className="grid grid-cols-[6rem_1fr] gap-3">
            <div className="grid gap-2">
              <Label htmlFor={`${id}-year`}>Year</Label>
              <Input id={`${id}-year`} inputMode="numeric" maxLength={4} value={year} onChange={(event) => metadata(setYear)(event.target.value)} />
            </div>
            <div className="grid gap-2">
              <Label htmlFor={`${id}-doi`}>DOI</Label>
              <Input id={`${id}-doi`} maxLength={255} spellCheck={false} value={doi} onChange={(event) => metadata(setDoi)(event.target.value)} />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            The title and DOI let the knowledge graph find which papers cite this one.
          </p>
          <Button type="submit" disabled={upload.isPending}>
            <Upload aria-hidden />
            {upload.isPending ? "Uploading…" : "Upload and index"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
