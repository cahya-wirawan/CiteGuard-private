/* Upload or paste a chapter (W4-01): for an author who cannot put the thesis
   into the project directory on the server. The chapter (.tex) and optionally its
   .bib are sent to POST /projects/{id}/files, as files chosen here or as the text
   pasted into the two boxes; or the whole LaTeX project as a .zip goes to
   POST /projects/{id}/files/archive, which keeps its .tex, .md and .bib files
   with their folders. The API keeps each upload as a new version under
   `uploads/`, and the audit form then selects the new paths. `DeleteUpload`
   deletes one uploaded file again. */

import { Loader2, Trash2, Upload } from "lucide-react";
import { type FormEvent, useId, useState } from "react";

import { useDeleteThesisFile, useUploadThesisFiles, useUploadThesisProject } from "@/audit/runs";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { ApiError, describeError, type UploadedFiles, type UploadedProject } from "@/lib/api";
import { cn } from "@/lib/utils";
import { FormError } from "@/pages/LoginPage";

type Mode = "upload" | "project" | "paste";

const MODE_LABEL: Record<Mode, string> = {
  upload: "Upload files",
  project: "Upload a project",
  paste: "Paste text",
};

// latex-mcp reads files up to 5 MB, and the API refuses larger ones.
const MAX_BYTES = 5 * 1024 * 1024;
// The API's limit for a project archive.
const MAX_ARCHIVE_BYTES = 50 * 1024 * 1024;

const fileClass =
  "block w-full text-sm text-muted-foreground file:mr-3 file:rounded-md file:border file:border-input file:bg-card file:px-3 file:py-1.5 file:text-sm file:font-medium file:text-foreground hover:file:bg-accent focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring rounded-md";

const textareaClass =
  "min-h-40 w-full rounded-md border border-input bg-card px-3 py-2 font-mono text-xs shadow-xs outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring";

function uploadError(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "uploads_unavailable":
        return "This server does not accept uploaded chapters. Ask whoever runs it to put the thesis into the project directory.";
      case "file_too_large":
      case "not_utf8":
      case "empty_file":
      case "invalid_file_type":
      case "too_many_uploads":
      case "invalid_archive":
      case "no_thesis_files":
      case "too_many_files":
      case "archive_too_large":
      case "body_too_large":
        return error.detail ?? describeError(error);
    }
  }
  return describeError(error);
}

const pasted = (text: string, name: string) => new File([text], name, { type: "text/plain" });

export function ChapterUpload({
  projectId,
  onUploaded,
  onProjectUploaded,
}: {
  projectId: string;
  onUploaded: (uploaded: UploadedFiles) => void;
  onProjectUploaded: (uploaded: UploadedProject) => void;
}) {
  const id = useId();
  const upload = useUploadThesisFiles(projectId);
  const uploadProject = useUploadThesisProject(projectId);
  const [mode, setMode] = useState<Mode>("upload");
  const [archive, setArchive] = useState<File | null>(null);
  const [chapterFile, setChapterFile] = useState<File | null>(null);
  const [bibFile, setBibFile] = useState<File | null>(null);
  const [chapterText, setChapterText] = useState("");
  const [bibText, setBibText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  const chapter = mode === "upload" ? chapterFile : chapterText.trim() ? pasted(chapterText, "chapter.tex") : null;
  const bibliography =
    mode === "upload" ? bibFile : bibText.trim() ? pasted(bibText, "references.bib") : null;

  const sending = mode === "project" ? uploadProject : upload;

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (mode === "project") {
      if (!archive) return;
      if (archive.size > MAX_ARCHIVE_BYTES) {
        setProblem(`${archive.name} is larger than 50 MB. Leave the figures out of the .zip.`);
        return;
      }
      setProblem(null);
      uploadProject.mutate(archive, { onSuccess: (uploaded) => onProjectUploaded(uploaded) });
      return;
    }
    if (!chapter) return;
    const tooLarge = [chapter, bibliography].find((file) => file && file.size > MAX_BYTES);
    if (tooLarge) {
      setProblem(`${tooLarge.name} is larger than 5 MB, the most an audit reads.`);
      return;
    }
    setProblem(null);
    upload.mutate(
      { chapter, bibliography: bibliography ?? undefined },
      { onSuccess: (uploaded) => onUploaded(uploaded) },
    );
  };

  return (
    <form
      onSubmit={onSubmit}
      aria-labelledby={`${id}-title`}
      className="grid gap-4 rounded-lg border border-dashed bg-muted/30 p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 id={`${id}-title`} className="text-sm font-medium">
          Upload or paste a chapter
        </h3>
        <div role="radiogroup" aria-label="How to add the chapter" className="inline-flex rounded-md border bg-card p-0.5">
          {(["upload", "project", "paste"] as const).map((value) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={mode === value}
              onClick={() => setMode(value)}
              className={cn(
                "rounded px-3 py-1 text-xs font-medium focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring",
                mode === value ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {MODE_LABEL[value]}
            </button>
          ))}
        </div>
      </div>

      {mode === "project" ? (
        <div className="grid gap-2">
          <Label htmlFor={`${id}-archive`}>LaTeX project (.zip)</Label>
          <input
            id={`${id}-archive`}
            type="file"
            accept=".zip,application/zip"
            onChange={(event) => setArchive(event.target.files?.[0] ?? null)}
            className={fileClass}
            aria-describedby={`${id}-archive-help`}
          />
          <p id={`${id}-archive-help`} className="text-xs text-muted-foreground">
            The whole project as one .zip, for example from Overleaf’s Download → Source. Its .tex, .md
            and .bib files are kept with their folders; figures and other files are left out. Each chapter
            file is then audited on its own: choose it below.
          </p>
        </div>
      ) : mode === "upload" ? (
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-2">
            <Label htmlFor={`${id}-chapter-file`}>Chapter (.tex)</Label>
            <input
              id={`${id}-chapter-file`}
              type="file"
              accept=".tex,text/x-tex"
              onChange={(event) => setChapterFile(event.target.files?.[0] ?? null)}
              className={fileClass}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor={`${id}-bib-file`}>Bibliography (.bib, optional)</Label>
            <input
              id={`${id}-bib-file`}
              type="file"
              accept=".bib,text/x-bibtex"
              onChange={(event) => setBibFile(event.target.files?.[0] ?? null)}
              className={fileClass}
            />
          </div>
        </div>
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="grid gap-2">
            <Label htmlFor={`${id}-chapter-text`}>Chapter (LaTeX)</Label>
            <textarea
              id={`${id}-chapter-text`}
              value={chapterText}
              onChange={(event) => setChapterText(event.target.value)}
              placeholder={"\\section{Related Work}\nDiffusion models \\cite{ho2020denoising} …"}
              spellCheck={false}
              className={textareaClass}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor={`${id}-bib-text`}>Bibliography (BibTeX, optional)</Label>
            <textarea
              id={`${id}-bib-text`}
              value={bibText}
              onChange={(event) => setBibText(event.target.value)}
              placeholder={"@inproceedings{ho2020denoising,\n  title = {Denoising Diffusion Probabilistic Models},\n  …\n}"}
              spellCheck={false}
              className={textareaClass}
            />
          </div>
        </div>
      )}

      <p className="text-xs text-muted-foreground">
        Each upload is kept as a new version under <span className="font-mono">uploads/</span>; CiteGuard
        never changes it. An audit reads one file and does not follow{" "}
        <span className="font-mono">\input</span>, so a thesis split over several files is best sent as a
        project. The bibliography is optional: papers are matched to citations by cite key either way.
      </p>
      {(problem ?? (sending.isError ? uploadError(sending.error) : null)) && (
        <FormError message={problem ?? uploadError(sending.error)} />
      )}
      <Button
        type="submit"
        variant="outline"
        disabled={(mode === "project" ? !archive : !chapter) || sending.isPending}
        className="self-start"
      >
        {sending.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Upload aria-hidden />}
        {mode === "project" ? "Add the project" : "Add the chapter"}
      </Button>
    </form>
  );
}

export const isUploaded = (path: string) => path.startsWith("uploads/");

function deleteError(error: unknown): string {
  if (error instanceof ApiError && (error.code === "file_in_use" || error.code === "file_not_found")) {
    return error.detail ?? describeError(error);
  }
  return describeError(error);
}

/** Deletes an uploaded chapter or .bib after an inline confirmation. Files in the
 * project directory are never offered: the API refuses them. */
export function DeleteUpload({
  projectId,
  path,
  onDeleted,
}: {
  projectId: string;
  path: string;
  onDeleted: () => void;
}) {
  const remove = useDeleteThesisFile(projectId);
  const [confirming, setConfirming] = useState(false);

  if (!confirming) {
    return (
      <Button
        type="button"
        variant="ghost"
        size="sm"
        onClick={() => {
          remove.reset();
          setConfirming(true);
        }}
        className="justify-self-start text-muted-foreground"
      >
        <Trash2 aria-hidden />
        Delete this upload
      </Button>
    );
  }
  return (
    <div role="group" aria-label={`Delete ${path}`} className="grid gap-2 rounded-md border bg-muted/30 p-3 text-sm">
      <p>
        Delete <span className="font-mono text-xs break-all">{path}</span>? Earlier audits of it keep their
        results, but their workbench no longer shows its text.
      </p>
      {remove.isError && <FormError message={deleteError(remove.error)} />}
      <div className="flex gap-2">
        <Button
          type="button"
          variant="destructive"
          size="sm"
          disabled={remove.isPending}
          onClick={() =>
            remove.mutate(path, {
              onSuccess: () => {
                setConfirming(false);
                onDeleted();
              },
            })
          }
        >
          {remove.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Trash2 aria-hidden />}
          Delete
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={() => setConfirming(false)}>
          Keep it
        </Button>
      </div>
    </div>
  );
}
