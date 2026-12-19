import type { Metadata } from "next";
import Link from "next/link";
import { Activity } from "lucide-react";
import Heartbeat from "@/components/landing/Heartbeat";
import SignInButton from "@/components/landing/SignInButton";

export const metadata: Metadata = {
  title: "SiteOps: keep every server and site alive",
  description:
    "Monitor your servers and Docker sites, get alerts on your phone, and restart, redeploy or open a terminal from the browser.",
};

const STEPS = [
  {
    title: "Create your workspace",
    body: "Sign up and you become its admin. Add your team as admins who can act, or viewers who can only look.",
  },
  {
    title: "Run one command on a server",
    body: "Add a server and SiteOps gives you a single install command. Paste it on the server; running sites are not touched.",
    code: "curl -fsSL https://<your-siteops>/install.sh | sudo … bash -s -- <server> <one-time key>",
  },
  {
    title: "Watch it report in",
    body: "The agent connects out to SiteOps and reports every 15 seconds. Each Docker container shows up as a site, with no port to open.",
  },
];

const CAPABILITIES = [
  {
    title: "See",
    body: "CPU, memory, disk and network for every server and container, with 7 days of history on a dashboard you arrange yourself.",
  },
  {
    title: "Act",
    body: "Restart, redeploy, roll back, reload nginx, tail live logs or open a recorded terminal, from your phone.",
  },
  {
    title: "Hear about it first",
    body: "Push alerts when a server goes quiet, a site stops, a disk fills up, a website stops answering or a certificate is about to expire.",
  },
];

const SAFEGUARDS = [
  ["Two-factor sign-in", "An authenticator code on top of the password, for every account."],
  ["Password check before risky actions", "Restarts, rollbacks and terminals ask again if you signed in more than 5 minutes ago."],
  ["Agents only dial out", "Servers connect to SiteOps; nothing on them listens for incoming connections."],
  ["A fixed list of commands", "The agent runs only the actions SiteOps offers, and checks every container name it is given."],
  ["One workspace per team", "Each workspace sees only its own servers, sites, alerts and people."],
  ["Every action on record", "Who did what, when and with what result, plus a recording of each terminal session."],
];

function Logo() {
  return (
    <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight text-fg">
      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-accent text-white">
        <Activity className="h-4 w-4" aria-hidden />
      </span>
      SiteOps
    </Link>
  );
}

function ExampleServer() {
  const readouts = [
    ["CPU", "18%"],
    ["Memory", "42%"],
    ["Disk", "61%"],
  ];
  return (
    <figure className="rounded-2xl border border-line-strong bg-surface p-5 shadow-[0_24px_80px_-32px_rgba(57,135,229,0.35)] sm:p-6">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <span className="relative flex h-2.5 w-2.5" aria-hidden>
            <span className="pulse-dot absolute inset-0 rounded-full bg-good" />
            <span className="relative h-2.5 w-2.5 rounded-full bg-good" />
          </span>
          <span className="font-mono text-sm text-fg">web-01</span>
        </div>
        <span className="text-xs text-muted">Last report 4 seconds ago</span>
      </div>
      <div className="my-5">
        <Heartbeat />
      </div>
      <dl className="grid grid-cols-3 gap-3 border-t border-line pt-4">
        {readouts.map(([label, value]) => (
          <div key={label}>
            <dt className="text-xs text-muted">{label}</dt>
            <dd className="mt-0.5 text-lg font-semibold tabular-nums text-fg">{value}</dd>
          </div>
        ))}
      </dl>
      <figcaption className="mt-4 text-xs text-muted">Example server. Each beat is one report from its agent.</figcaption>
    </figure>
  );
}

export default function LandingPage() {
  return (
    <div className="min-h-dvh bg-page text-fg">
      <header className="mx-auto flex h-16 max-w-6xl items-center justify-between px-5 sm:px-8">
        <Logo />
        <nav className="flex items-center gap-1 text-sm sm:gap-2" aria-label="Main">
          <a href="#how-it-works" className="hidden rounded-lg px-3 py-2 text-fg-2 hover:text-fg sm:block">
            How it works
          </a>
          <a href="#security" className="hidden rounded-lg px-3 py-2 text-fg-2 hover:text-fg sm:block">
            Security
          </a>
          <SignInButton />
        </nav>
      </header>

      <main>
        <section className="mx-auto grid max-w-6xl items-center gap-12 px-5 pb-20 pt-10 sm:px-8 lg:grid-cols-[1.1fr_1fr] lg:gap-16 lg:pt-20">
          <div>
            <h1 className="max-w-xl text-[2.6rem] font-semibold leading-[1.05] tracking-[-0.03em] text-fg sm:text-6xl">
              Know your servers are alive. Fix them when they aren&apos;t.
            </h1>
            <p className="mt-6 max-w-lg text-lg leading-relaxed text-fg-2">
              SiteOps watches every server and website you run, tells your phone the moment one stops, and lets you
              restart, redeploy or open a terminal from the browser.
            </p>
            <div className="mt-9 flex flex-wrap items-center gap-3">
              <Link
                href="/signup"
                className="inline-flex h-11 items-center justify-center rounded-lg bg-accent px-5 text-[15px] font-medium text-white transition-colors hover:bg-accent-strong"
              >
                Create a workspace
              </Link>
              <Link
                href="/login"
                className="inline-flex h-11 items-center justify-center rounded-lg border border-line-strong px-5 text-[15px] font-medium text-fg transition-colors hover:bg-surface-2"
              >
                Sign in
              </Link>
            </div>
          </div>
          <ExampleServer />
        </section>

        <section id="how-it-works" className="scroll-mt-8 border-t border-line">
          <div className="mx-auto max-w-6xl px-5 py-20 sm:px-8">
            <h2 className="max-w-2xl text-3xl font-semibold tracking-tight text-fg sm:text-4xl">
              From sign-up to your first live server in a few minutes
            </h2>
            <ol className="mt-12 grid gap-10 lg:grid-cols-3 lg:gap-8">
              {STEPS.map((step, i) => (
                <li key={step.title} className="min-w-0">
                  <span className="flex h-8 w-8 items-center justify-center rounded-full border border-line-strong font-mono text-sm text-fg-2">
                    {i + 1}
                  </span>
                  <h3 className="mt-5 text-lg font-medium text-fg">{step.title}</h3>
                  <p className="mt-2 leading-relaxed text-fg-2">{step.body}</p>
                  {step.code && (
                    <pre className="mt-4 whitespace-pre-wrap break-all rounded-lg border border-line bg-[#0a0a09] p-3 font-mono text-[12.5px] leading-relaxed text-fg-2">
                      <code>{step.code}</code>
                    </pre>
                  )}
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section className="border-t border-line">
          <div className="mx-auto max-w-6xl px-5 py-20 sm:px-8">
            <h2 className="max-w-2xl text-3xl font-semibold tracking-tight text-fg sm:text-4xl">
              Everything you used to SSH in for
            </h2>
            <div className="mt-12 grid gap-10 sm:grid-cols-3 sm:gap-8">
              {CAPABILITIES.map((c) => (
                <div key={c.title} className="border-l-2 border-accent pl-5">
                  <h3 className="text-lg font-medium text-fg">{c.title}</h3>
                  <p className="mt-2 leading-relaxed text-fg-2">{c.body}</p>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section id="security" className="scroll-mt-8 border-t border-line">
          <div className="mx-auto grid max-w-6xl gap-12 px-5 py-20 sm:px-8 lg:grid-cols-[1fr_1.6fr]">
            <div>
              <h2 className="text-3xl font-semibold tracking-tight text-fg sm:text-4xl">
                Built for something that can restart production
              </h2>
              <p className="mt-4 leading-relaxed text-fg-2">
                SiteOps can open a root shell on your servers, so access to it is guarded at every step.
              </p>
            </div>
            <dl className="grid gap-x-8 gap-y-7 sm:grid-cols-2">
              {SAFEGUARDS.map(([title, body]) => (
                <div key={title}>
                  <dt className="font-medium text-fg">{title}</dt>
                  <dd className="mt-1.5 text-[15px] leading-relaxed text-fg-2">{body}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>

        <section className="border-t border-line">
          <div className="mx-auto flex max-w-6xl flex-col items-start gap-6 px-5 py-20 sm:px-8 md:flex-row md:items-center md:justify-between">
            <h2 className="max-w-xl text-3xl font-semibold tracking-tight text-fg">
              Stop opening a laptop for a two-minute fix.
            </h2>
            <Link
              href="/signup"
              className="inline-flex h-11 items-center justify-center rounded-lg bg-accent px-5 text-[15px] font-medium text-white transition-colors hover:bg-accent-strong"
            >
              Create a workspace
            </Link>
          </div>
        </section>
      </main>

      <footer className="border-t border-line">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-5 py-8 text-sm text-muted sm:px-8">
          <span>SiteOps by theangaarlabs</span>
          <Link href="/login" className="hover:text-fg">
            Sign in
          </Link>
        </div>
      </footer>
    </div>
  );
}
