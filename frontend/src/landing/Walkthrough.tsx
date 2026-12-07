/* "How you use it" on the landing page (W4-09): the four steps of the project page's
   getting-started list, each with a small drawing of the screen where it happens.
   The reader moves through them with Back and Next or the step list; nothing plays
   by itself. The drawings are built from the app's own tokens and use the labels of
   the real controls, so change them when those labels change. They are decoration:
   each step's text says the same in words. */

import { Check, ChevronLeft, ChevronRight, FileText, Play } from "lucide-react";
import { type ReactNode, useState } from "react";

import { StatusBadge } from "@/audit/StatusBadge";
import { Button } from "@/components/ui/button";

interface Step {
  title: string;
  text: string;
  drawing: () => ReactNode;
}

const STEPS: Step[] = [
  {
    title: "Add a chapter",
    text: "Create a project for your thesis. On its page, under Audit a chapter, upload or paste a chapter's LaTeX with its .bib file. Each upload is kept as a new version.",
    drawing: ChapterDrawing,
  },
  {
    title: "Add the papers it cites",
    text: "On the corpus page, CiteGuard lists the papers the chapter cites and finds an open copy of each. Exact matches are ticked for you; you add them, or upload the PDFs yourself. A paper can be searched after about a minute.",
    drawing: CorpusDrawing,
  },
  {
    title: "Audit the chapter",
    text: "Choose the chapter and start the audit. The workbench opens at once and fills in as each claim is checked.",
    drawing: AuditDrawing,
  },
  {
    title: "Review the result",
    text: "Select an underlined sentence to see its verdict, the quote from the paper and its page. Accept or dismiss each suggested patch, then apply the accepted ones to your thesis.",
    drawing: ReviewDrawing,
  },
];

export function Walkthrough() {
  const [index, setIndex] = useState(0);
  const step = STEPS[index]!;
  const Drawing = step.drawing;

  return (
    <div className="grid gap-y-6 lg:grid-cols-[minmax(0,40rem)_17rem] lg:gap-x-16">
      <div className="min-w-0">
        <div
          key={index}
          className="grid h-72 place-items-center overflow-hidden rounded-lg border bg-muted/60 p-5 motion-safe:animate-in motion-safe:fade-in motion-safe:duration-300"
          aria-hidden
        >
          <Drawing />
        </div>
        <div aria-live="polite" className="mt-5">
          <h3 className="font-sans text-base font-semibold">
            {index + 1}. {step.title}
          </h3>
          <p className="mt-2 font-serif text-lg leading-[1.7]">{step.text}</p>
        </div>
        <div className="mt-5 flex gap-3">
          <Button variant="outline" size="sm" disabled={index === 0} onClick={() => setIndex(index - 1)}>
            <ChevronLeft aria-hidden />
            Back
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={index === STEPS.length - 1}
            onClick={() => setIndex(index + 1)}
          >
            Next
            <ChevronRight aria-hidden />
          </Button>
        </div>
      </div>
      <ol className="self-start border-l-2 pl-4 text-sm" aria-label="Steps">
        {STEPS.map((item, i) => (
          <li key={item.title}>
            <button
              type="button"
              onClick={() => setIndex(i)}
              aria-current={i === index ? "step" : undefined}
              className={`w-full rounded-md px-2 py-1.5 text-left ${i === index ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground"}`}
            >
              {i + 1}. {item.title}
            </button>
          </li>
        ))}
      </ol>
    </div>
  );
}

/* The drawings: small, still pictures of the four screens. */

function Frame({ title, children, className }: { title?: string; children: ReactNode; className?: string }) {
  return (
    <div className={`w-full max-w-md rounded-lg border bg-card p-4 text-xs shadow-sm ${className ?? ""}`}>
      {title && <p className="mb-3 text-sm font-semibold">{title}</p>}
      {children}
    </div>
  );
}

function FileRow({ name }: { name: string }) {
  return (
    <div className="flex items-center gap-2 rounded-md border px-2.5 py-1.5 font-mono">
      <FileText className="size-3.5 text-muted-foreground" />
      {name}
    </div>
  );
}

function ChapterDrawing() {
  return (
    <Frame title="Audit a chapter">
      <p className="mb-3 font-medium text-muted-foreground">Upload or paste a chapter</p>
      <div className="grid gap-2">
        <FileRow name="results.tex" />
        <FileRow name="references.bib" />
      </div>
      <div className="mt-3 inline-flex rounded-md bg-primary px-2.5 py-1 text-primary-foreground">
        Upload
      </div>
    </Frame>
  );
}

function CorpusDrawing() {
  const rows: [string, string, boolean][] = [
    ["novak2020", "arXiv", true],
    ["lindqvist2021", "aclanthology.org", true],
    ["marsh2022", "Matched by title only", false],
  ];
  return (
    <Frame title="Papers a chapter cites">
      <div className="grid gap-1.5">
        {rows.map(([key, source, ticked]) => (
          <div key={key} className="grid grid-cols-[1rem_7rem_minmax(0,1fr)] items-center gap-2">
            <span
              className={`grid size-3.5 place-items-center rounded-sm border ${ticked ? "border-primary bg-primary text-primary-foreground" : "border-input"}`}
            >
              {ticked && <Check className="size-3" />}
            </span>
            <span className="font-mono">{key}</span>
            <span className="truncate text-muted-foreground">{source}</span>
          </div>
        ))}
      </div>
      <div className="mt-3 inline-flex rounded-md bg-primary px-2.5 py-1 text-primary-foreground">
        Add 2 papers
      </div>
    </Frame>
  );
}

function AuditDrawing() {
  return (
    <div className="grid w-full max-w-md gap-3">
      <Frame title="Audit a chapter">
        <p className="mb-1 text-muted-foreground">Chapter</p>
        <div className="rounded-md border px-2.5 py-1.5 font-mono">uploads/results.tex</div>
        <div className="mt-3 inline-flex items-center gap-1.5 rounded-md bg-primary px-2.5 py-1 text-primary-foreground">
          <Play className="size-3" />
          Start the audit
        </div>
      </Frame>
      <Frame>
        <div className="flex items-center justify-between gap-3">
          <span className="font-mono">results.tex</span>
          <span className="text-muted-foreground">Running</span>
        </div>
        <div className="mt-2 h-1 overflow-hidden rounded-full bg-muted">
          <div className="h-full w-[39%] rounded-full bg-primary/60" />
        </div>
      </Frame>
    </div>
  );
}

function ReviewDrawing() {
  return (
    <div className="grid w-full max-w-2xl grid-cols-2 gap-2 text-[0.7rem] leading-relaxed sm:grid-cols-[1.2fr_1fr_1fr] sm:text-xs">
      <div className="hidden min-w-0 rounded-lg border bg-card p-3 font-mono sm:block">
        <p className="cg-supported">
          <span className="cg-claim cursor-auto">Dense retrievers reach 71.3\%</span>
        </p>
        <p className="mt-2 cg-contradicted">
          <span className="cg-claim cursor-auto">The model reaches 94.2\%</span>
        </p>
        <p className="mt-2 text-muted-foreground">The gap narrows on longer</p>
      </div>
      <div className="min-w-0 rounded-lg border bg-card p-3">
        <StatusBadge variant="contradicted" className="text-[0.7rem]" />
        <p className="mt-2 font-serif">“…reaches an accuracy of 91.8%.”</p>
        <p className="mt-1 font-mono text-muted-foreground">novak2020, p. 7</p>
      </div>
      <div className="min-w-0 rounded-lg border bg-card p-3">
        <p className="font-mono text-status-contradicted">-94.2\%</p>
        <p className="font-mono text-status-supported">+91.8\%</p>
        <div className="mt-2 flex flex-wrap gap-1">
          <span className="rounded-md bg-primary px-1.5 py-0.5 text-primary-foreground">Accept</span>
          <span className="rounded-md border px-1.5 py-0.5">Dismiss</span>
        </div>
      </div>
    </div>
  );
}
