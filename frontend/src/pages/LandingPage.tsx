import type { ReactNode } from "react";
import { Link } from "react-router";

import { StatusBadge } from "@/audit/StatusBadge";
import { useCurrentUser } from "@/auth/session";
import { PageTitle, SkipLink } from "@/components/AppShell";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Button } from "@/components/ui/button";

/* What CiteGuard is, in brief, for a visitor who has not logged in (and at /about for one who
   has). The page is laid out like an annotated manuscript: the explanation runs in
   the text column and short notes stand in the margin beside the passage they
   belong to, the way a supervisor marks a draft. Below the large breakpoint the
   notes follow their passage. The example sentence, paper and numbers are invented. */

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

/** The example below the heading: a sentence of a chapter's LaTeX source, underlined like a contradicted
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
        <div className="grid items-center gap-y-12 lg:grid-cols-[minmax(0,40rem)_minmax(0,1fr)] lg:gap-x-16">
          <div className="min-w-0">
            <h1 className="max-w-[22ch] font-serif text-4xl leading-[1.15] font-medium tracking-tight text-balance sm:text-5xl">
              Every cited claim in a thesis chapter, checked against the paper it cites.
            </h1>
            <p className="mt-6 font-serif text-xl leading-[1.65] text-pretty text-muted-foreground">
              CiteGuard reads a LaTeX or Markdown chapter sentence by sentence. For each sentence that
              cites a paper, it finds the passage in that paper, decides whether the passage supports
              the sentence, and quotes the words its verdict rests on. Where the sentence is wrong, it
              drafts a patch for you to review; it never changes your files.
            </p>
          </div>
          <img
            src="/hero-image.jpg"
            width={768}
            height={512}
            alt="A chapter's sentence says the fine-tuned model reaches 94.2% accuracy; a line runs from that number to page 7 of the cited paper, which reports 91.8%."
            className="h-auto w-full max-w-xl rounded-lg border shadow-sm"
          />
        </div>

        <div className="mt-16 sm:mt-20">
          <AnnotatedExcerpt />
        </div>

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

        <Row className="mt-24">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-3 border-t pt-8">
            {action}
            <p className="text-sm text-muted-foreground">
              A short walkthrough follows your first login.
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
