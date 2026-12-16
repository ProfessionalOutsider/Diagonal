import { useState } from 'react';
import { Check, Copy, Download, GitBranch, ShieldCheck, Terminal } from 'lucide-react';

interface CommandStep {
  number: string;
  title: string;
  description: string;
  command: string;
}

const GITHUB_STEPS: CommandStep[] = [
  {
    number: '1',
    title: 'In AI Studio separat auf GitHub pushen',
    description:
      'Oben auf das GitHub-Symbol klicken (privates public/assets/aistudio/ wird per .gitignore ignoriert; zenobd/ liegt fix und fertig gepatcht im Repo).',
    command: 'git clone <DEIN_SEPARATES_AISTUDIO_REPO> /tmp/zenobd-stage',
  },
  {
    number: '2',
    title: 'Fertigen zenobd/-Stand übernehmen & testen',
    description:
      'Kopiert den kompletten v1.0.0-Stand (DE/EN, gehärtet, MkDocs, 46 Tests) in dein ZenOBD-Repo — ohne manuellen Patcher-Download.',
    command:
      'rsync -a --delete --exclude=.git /tmp/zenobd-stage/zenobd/ ~/Downloads/zenobd/ && cd ~/Downloads/zenobd && python3 -m unittest discover -s tests -v',
  },
  {
    number: '3',
    title: 'Release committen, pushen & Flatpak bauen',
    description: 'Schreibt den sauberen v1.0.0-Release-Commit in dein ZenOBD-Repo und baut das Flatpak.',
    command:
      'cd ~/Downloads/zenobd && git add -A && git commit -m "Release v1.0.0: DE/EN, security hardening, MkDocs" && git push && ./build.sh',
  },
];

const STEPS: CommandStep[] = [
  {
    number: '1',
    title: 'Backup anlegen (optional, aber sicher)',
    description: 'Sichert deinen aktuellen ZenOBD-Ordner vor dem Patch.',
    command: 'cp -r ~/Downloads/zenobd ~/Downloads/zenobd_backup',
  },
  {
    number: '2',
    title: 'Trockenlauf prüfen',
    description: 'Zeigt nur an, was geändert würde (inkl. Entfernen der Notizen-Seite).',
    command: 'python3 ~/Downloads/zenobd_freeze_patch.py ~/Downloads/zenobd --dry-run',
  },
  {
    number: '3',
    title: 'Patch anwenden',
    description: 'Schreibt alle Änderungen sicher und wiederholbar.',
    command: 'python3 ~/Downloads/zenobd_freeze_patch.py ~/Downloads/zenobd',
  },
  {
    number: '4',
    title: 'Tests & Plugin-Linter ausführen',
    description: 'Prüft alle 46 Unit-Tests (inkl. Security-, Release- & DE/EN-Checks) und die Test-Fixtures.',
    command:
      'cd ~/Downloads/zenobd && python3 -m unittest discover -s tests -v && python3 tools/zenobd_lint.py --replay tests/fixtures',
  },
  {
    number: '5',
    title: 'Flatpak bauen & starten',
    description: 'Baut die App neu und startet ZenOBD.',
    command: 'cd ~/Downloads/zenobd && ./build.sh && flatpak run org.zenobd.ZenOBD',
  },
];

export default function App() {
  const [downloading, setDownloading] = useState(false);
  const [downloaded, setDownloaded] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  async function handleDownload() {
    setDownloading(true);
    setDownloadError(null);
    try {
      const response = await fetch('/zenobd_freeze_patch.py');
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'zenobd_freeze_patch.py';
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setDownloaded(true);
    } catch {
      setDownloadError(
        'Direktdownload wurde blockiert. Öffne links oben das Code-Symbol (<>) und lade public/zenobd_freeze_patch.py herunter.'
      );
    } finally {
      setDownloading(false);
    }
  }

  async function handleCopy(key: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => {
        setCopiedKey((curr) => (curr === key ? null : curr));
      }, 1800);
    } catch {
      setCopiedKey(null);
    }
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 antialiased">
      <div className="mx-auto max-w-3xl px-6 py-12">
        <header className="mb-8 border-b border-slate-800 pb-6">
          <div className="mb-3 flex items-center gap-2 text-sm font-medium text-emerald-400">
            <ShieldCheck className="h-4 w-4" />
            <span>ZenOBD · Release v1.0.0 (DE/EN &amp; Gehärtet)</span>
          </div>
          <h1 className="text-3xl font-semibold tracking-tight text-white">
            zenobd_freeze_patch.py
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-slate-400">
            Idempotentes Python-3-Skript für dein{' '}
            <code className="rounded bg-slate-900 px-1.5 py-0.5 text-slate-200">
              ZenOBD
            </code>
            -Repository (<code className="text-slate-300">v1.0.0</code>). Ergänzt eine
            vollständige Deutsch/Englisch-Übersetzung (<code className="text-slate-300">src/i18n/en.json</code>{' '}
            mit Auto-Locale &amp; Sprachwahl beim nächsten Start), behebt das
            CSV-Fadenkreuz-Springen (feste einzeilige Daueranzeige +{' '}
            <code className="text-slate-300">Fadenkreuz</code>-Toggle), härtet Transport-,
            Rohbefehl- (<code className="text-slate-300">2E/3B</code>-Freeze) &amp;
            Symlink-Prüfungen beim Export, entfernt{' '}
            <code className="text-slate-300">plugins_pack/</code> sowie unfertige
            Codierungs-UI und ergänzt{' '}
            <code className="text-slate-300">.github/workflows/ci.yml</code>, ein
            portables <code className="text-slate-300">build.sh</code> sowie eine
            schlanke MkDocs-Dokumentation (<code className="text-slate-300">docs/</code>,{' '}
            <code className="text-slate-300">mkdocs.yml</code> &amp; GitHub-Pages-Workflow,
            46 Unit-Tests).
          </p>

          <div className="mt-6 flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={handleDownload}
              disabled={downloading}
              className="inline-flex cursor-pointer items-center gap-2 rounded-lg bg-emerald-500 px-5 py-3 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-60"
            >
              <Download className="h-4 w-4" />
              {downloading
                ? 'Wird vorbereitet…'
                : downloaded
                  ? 'Erneut herunterladen (zenobd_freeze_patch.py)'
                  : 'zenobd_freeze_patch.py herunterladen'}
            </button>

            <a
              href="/zenobd_freeze_patch.py"
              download="zenobd_freeze_patch.py"
              className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-4 py-3 text-sm font-medium text-slate-200 transition hover:border-slate-500 hover:bg-slate-800"
            >
              Direktlink (Rechtsklick → Speichern unter)
            </a>
          </div>

          {downloaded && (
            <p className="mt-3 text-sm text-emerald-400">
              Download gestartet — speichere die Datei in{' '}
              <code className="rounded bg-slate-900 px-1.5 py-0.5 text-emerald-300">
                ~/Downloads/zenobd_freeze_patch.py
              </code>{' '}
              und führe die Schritte unten im Terminal aus.
            </p>
          )}
          {downloadError && (
            <p className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
              {downloadError}
            </p>
          )}
        </header>

        <section className="mb-10 space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-emerald-400">
            <GitBranch className="h-4 w-4" />
            <span>Vereinfachte GitHub-Pipeline (separates Repo)</span>
          </div>

          {GITHUB_STEPS.map((step) => {
            const key = `gh-${step.number}`;
            const isCopied = copiedKey === key;
            return (
              <div
                key={key}
                className="rounded-xl border border-emerald-500/25 bg-slate-900/70 p-4"
              >
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <h2 className="text-base font-medium text-white">
                      {step.number}. {step.title}
                    </h2>
                    <p className="mt-0.5 text-sm text-slate-400">{step.description}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleCopy(key, step.command)}
                    className="inline-flex shrink-0 cursor-pointer items-center gap-1.5 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:border-slate-500 hover:bg-slate-700"
                  >
                    {isCopied ? (
                      <>
                        <Check className="h-3.5 w-3.5 text-emerald-400" />
                        <span>Kopiert</span>
                      </>
                    ) : (
                      <>
                        <Copy className="h-3.5 w-3.5" />
                        <span>Kopieren</span>
                      </>
                    )}
                  </button>
                </div>

                <pre className="mt-3 overflow-x-auto rounded-lg bg-slate-950 px-3.5 py-2.5 font-mono text-xs text-emerald-300">
                  <code>{step.command}</code>
                </pre>
              </div>
            );
          })}
        </section>

        <section className="space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-400">
            <Terminal className="h-4 w-4" />
            <span>Alternativ: Offline-Patcher im Terminal</span>
          </div>

          {STEPS.map((step) => {
            const isCopied = copiedKey === step.number;
            return (
              <div
                key={step.number}
                className="rounded-xl border border-slate-800 bg-slate-900/70 p-4"
              >
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <h2 className="text-base font-medium text-white">
                      {step.number}. {step.title}
                    </h2>
                    <p className="mt-0.5 text-sm text-slate-400">{step.description}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleCopy(step.number, step.command)}
                    className="inline-flex shrink-0 cursor-pointer items-center gap-1.5 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:border-slate-500 hover:bg-slate-700"
                  >
                    {isCopied ? (
                      <>
                        <Check className="h-3.5 w-3.5 text-emerald-400" />
                        <span>Kopiert</span>
                      </>
                    ) : (
                      <>
                        <Copy className="h-3.5 w-3.5" />
                        <span>Kopieren</span>
                      </>
                    )}
                  </button>
                </div>

                <pre className="mt-3 overflow-x-auto rounded-lg bg-slate-950 px-3.5 py-2.5 font-mono text-xs text-emerald-300">
                  <code>{step.command}</code>
                </pre>
              </div>
            );
          })}
        </section>
      </div>
    </div>
  );
}
