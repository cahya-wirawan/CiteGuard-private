import type { ReactNode } from "react";
import { Link } from "react-router";

import { StatusBadge } from "@/audit/StatusBadge";
import { useCurrentUser } from "@/auth/session";
import { PageTitle, SkipLink } from "@/components/AppShell";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";
import { Walkthrough } from "@/landing/Walkthrough";

/* What CiteGuard is, for a visitor who has not logged in (and at /about for one who
   has). The page is laid out like an annotated manuscript: the explanation runs in
   the text column and short notes stand in the margin beside the passage they
   belong to, the way a supervisor marks a draft. Below the large breakpoint the
   notes follow their passage. The example sentence, paper and numbers are invented. */

const STEPS: { name: string; text: string }[] = [
  {
    name: "Extract",
    text: "Each sentence that cites a paper becomes a claim, one for every key it cites.",
  },
  {
    name: "Look up",
    text: "A claim already checked against the same version of the same paper is taken from the claim cache.",
  },
  {
    name: "Retrieve",
    text: "Passages are searched in the cited paper only, ranked by its words and by their meaning together.",
  },
  {
    name: "Sanitise",
    text: "Invisible characters and instruction-like text are removed, and what is left is marked as untrusted.",
  },
  {
    name: "Judge",
    text: "A model without any tools reads the passages and answers in a fixed schema: a verdict, a quote and where the quote is.",
  },
  {
    name: "Verify",
    text: "Code checks that the quote appears word for word in the passages. If it does not, the judge tries again, at most twice.",
  },
  {
    name: "Patch",
    text: "For a sentence that is wrong, a diff of its lines, and papers from your corpus that might fit better.",
  },
];

function Row({
  children,
  note,
  className,
}: {
  children: ReactNode;
  note?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`grid gap-y-5 lg:grid-cols-[minmax(0,40rem)_17rem] lg:gap-x-16 ${className ?? ""}`}
    >
      <div className="min-w-0">{children}</div>
      {note && (
        <div className="self-start border-l-2 pl-4 text-sm leading-relaxed text-muted-foreground lg:pt-1">
          {note}
        </div>
      )}
    </div>
  );
}

function Section({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <section className="mt-24" aria-labelledby={idOf(title)}>
      <Row note={note}>
        <h2 id={idOf(title)} className="font-serif text-2xl font-medium tracking-tight">
          {title}
        </h2>
        <div className="mt-5 grid gap-5 font-serif text-lg leading-[1.7]">{children}</div>
      </Row>
    </section>
  );
}

const idOf = (title: string) => title.toLowerCase().replace(/[^a-z]+/g, "-");

/** The opening: a sentence of a chapter's LaTeX source, underlined like a contradicted
 * claim in the workbench, with CiteGuard's note in the margin. */
function AnnotatedExcerpt() {
  return (
    <figure aria-labelledby="excerpt-caption" className="cg-contradicted">
      <Row
        note={
          <div className="grid gap-3 text-foreground motion-safe:animate-note-in">
            <StatusBadge variant="contradicted" className="justify-self-start" />
            <p className="font-mono text-xs text-muted-foreground">novak2020, p. 7</p>
            <blockquote className="font-serif text-base leading-relaxed">
              “On the held-out set, the fine-tuned model reaches an accuracy of 91.8%.”
            </blockquote>
            <p className="text-sm text-muted-foreground">The chapter says 94.2; the paper says 91.8.</p>
          </div>
        }
      >
        <div className="rounded-lg border bg-card px-4 py-5 font-mono text-[0.85rem] leading-8 sm:px-6">
          <SourceLine number={21}>
            <span className="text-muted-foreground">\subsection{"{"}Results{"}"}</span>
          </SourceLine>
          <SourceLine number={22}>
            <span className="cg-claim cursor-auto motion-safe:animate-claim-mark">
              The fine-tuned model reaches 94.2\% accuracy{" "}
              <span className="cg-cite cursor-auto px-0.5">\parencite{"{"}novak2020{"}"}</span>.
            </span>
          </SourceLine>
          <SourceLine number={23}>
            <span className="text-muted-foreground">
              The gap to the baseline narrows on longer documents.
            </span>
          </SourceLine>
        </div>
      </Row>
      <figcaption id="excerpt-caption" className="mt-3 text-sm text-muted-foreground">
        A sentence from an example chapter and CiteGuard’s note on it. The paper and its numbers
        are invented.
      </figcaption>
    </figure>
  );
}

function SourceLine({ number, children }: { number: number; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[2.5ch_minmax(0,1fr)] gap-x-4">
      <span className="text-right text-muted-foreground/70 select-none" aria-hidden>
        {number}
      </span>
      <span className="break-words">{children}</span>
    </div>
  );
}

function Diff() {
  const removed = "-The fine-tuned model reaches 94.2\\% accuracy \\parencite{novak2020}.";
  const added = "+The fine-tuned model reaches 91.8\\% accuracy \\parencite{novak2020}.";
  return (
    <pre
      className="overflow-x-auto rounded-lg border bg-card px-4 py-4 font-mono text-[0.8rem] leading-6 sm:px-6"
      aria-label="A patch for line 22 of chapters/results.tex"
    >
      <span className="text-muted-foreground">--- a/chapters/results.tex{"\n"}+++ b/chapters/results.tex{"\n"}@@ -22 +22 @@{"\n"}</span>
      <span className="block w-max min-w-full bg-status-contradicted-soft text-status-contradicted">{removed}</span>
      <span className="block w-max min-w-full bg-status-supported-soft text-status-supported">{added}</span>
    </pre>
  );
}

export function LandingPage() {
  const { data: user } = useCurrentUser();
  const action = user ? (
    <Button asChild>
      <Link to="/projects">Open your projects</Link>
    </Button>
  ) : (
    <Button asChild>
      <Link to="/login">Log in</Link>
    </Button>
  );

  return (
    <div className="flex min-h-svh flex-col">
      <PageTitle title={user ? "About" : undefined} />
      <SkipLink />
      <header className="mx-auto flex h-16 w-full max-w-6xl items-center justify-between gap-4 px-6">
        <Link to="/" className="rounded-sm font-serif text-xl font-semibold tracking-tight">
          CiteGuard
        </Link>
        <div className="flex items-center gap-3">
          <ThemeToggle />
          {action}
        </div>
      </header>

      <main id="main" tabIndex={-1} className="mx-auto w-full max-w-6xl flex-1 px-6 pt-12 pb-24 focus:outline-none sm:pt-20">
        <AnnotatedExcerpt />

        <Row className="mt-16">
          <h1 className="max-w-[22ch] font-serif text-4xl leading-[1.15] font-medium tracking-tight text-balance sm:text-5xl">
            Every cited claim in a thesis chapter, checked against the paper it cites.
          </h1>
          <p className="mt-6 font-serif text-xl leading-[1.65] text-pretty text-muted-foreground">
            CiteGuard reads a LaTeX or Markdown chapter sentence by sentence. For each sentence that
            cites a paper, it finds the passage in that paper, decides whether the passage supports
            the sentence, and quotes the words its verdict rests on. Where the sentence is wrong, it
            drafts a patch for you to review.
          </p>
        </Row>

        <Section
          title="What it looks for"
          note={
            <div className="grid gap-3">
              <p>Each claim gets one of four verdicts.</p>
              <ul className="grid gap-2" aria-label="Verdicts">
                <li><StatusBadge variant="supported" /></li>
                <li><StatusBadge variant="partial" /></li>
                <li><StatusBadge variant="contradicted" /></li>
                <li><StatusBadge variant="not-found" /></li>
              </ul>
              <p>
                A verdict whose quote cannot be found in the paper is shown as{" "}
                <span className="font-medium text-foreground">Needs review</span>, never as a
                finding.
              </p>
            </div>
          }
        >
          <dl className="grid gap-5">
            <div>
              <dt className="font-sans text-base font-semibold">Unsupported claims</dt>
              <dd>The cited paper says nothing that backs the sentence, or says less than it claims.</dd>
            </div>
            <div>
              <dt className="font-sans text-base font-semibold">Numeric drift</dt>
              <dd>A number in the chapter differs from the one the paper reports: 94.2 where the table says 91.8.</dd>
            </div>
            <div>
              <dt className="font-sans text-base font-semibold">Swapped citation keys</dt>
              <dd>The sentence is right, but it cites the wrong paper, often a neighbour in the .bib file.</dd>
            </div>
          </dl>
        </Section>

        <section className="mt-24" aria-labelledby="how-you-use-it">
          <h2 id="how-you-use-it" className="font-serif text-2xl font-medium tracking-tight">
            How you use it
          </h2>
          <div className="mt-6">
            <Walkthrough />
          </div>
        </section>

        <Section
          title="How one claim is checked"
          note={
            <p>
              Three agents do the reading, judging and patching. The steps between them are plain
              code, so that what decides a verdict can be tested.
            </p>
          }
        >
          <ol className="grid gap-4">
            {STEPS.map((step, index) => (
              <li key={step.name} className="grid grid-cols-[2ch_minmax(0,1fr)] gap-x-4">
                <span className="pt-1 text-right font-sans text-sm text-muted-foreground tabular-nums" aria-hidden>
                  {index + 1}
                </span>
                <p>
                  <span className="font-sans text-base font-semibold">{step.name}.</span> {step.text}
                </p>
              </li>
            ))}
          </ol>
        </Section>

        <Section
          title="What you get back"
          note={
            <p>
              Dismiss a patch and ask CiteGuard to remember, and the same sentence is not raised
              again in later audits.
            </p>
          }
        >
          <p>
            A report of every claim with its verdict and the quote it rests on, the passage in the
            paper and its page, and a patch for each sentence that needs one. You accept or dismiss
            each patch, and apply the ones you accepted yourself.
          </p>
          <Diff />
        </Section>

        <Section
          title="What it will not do"
          note={
            <p>
              Papers are treated as untrusted input: a PDF can hide text that a reader cannot see
              but a model would follow.
            </p>
          }
        >
          <ul className="grid list-disc gap-3 pl-5 marker:text-muted-foreground">
            <li>Change your files. It reads the chapter and writes nothing back to it.</li>
            <li>
              Give a verdict it cannot quote. Every verdict except Not found carries a quote that
              code has found word for word in the paper.
            </li>
            <li>
              Follow instructions hidden in a paper. Hidden text is dropped when a paper is added,
              and the model that judges has no tools to misuse.
            </li>
            <li>
              Judge your argument. It checks whether a paper says what your sentence says, not
              whether the sentence belongs in the chapter.
            </li>
          </ul>
        </Section>

        <Section
          title="How it is measured"
          note={<p>The results are on the benchmark page once you have logged in.</p>}
        >
          <p>
            A benchmark of 180 claims: 90 as they were written and 90 changed on purpose, labelled
            by people without the help of a model. The full system is compared with five variants,
            each without one of its parts: the separate agents, the fixed answer schema, keyword
            search, the claim cache and the sanitiser.
          </p>
        </Section>

        <Row className="mt-24">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-3 border-t pt-8">
            {action}
            <p className="text-sm text-muted-foreground">
              Add the papers your chapter cites, then audit the chapter.
            </p>
          </div>
        </Row>
      </main>

      <footer className="mx-auto w-full max-w-6xl px-6 py-6 text-xs text-muted-foreground">
        CiteGuard {__APP_VERSION__}, a Master’s course project. MIT licence.
      </footer>
    </div>
  );
}
