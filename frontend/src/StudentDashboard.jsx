import { useEffect, useMemo, useState } from "react";
import {
  Award, BarChart3, BookOpen, CalendarDays, CheckCircle2, ChevronRight,
  Clock3, GraduationCap, History, LayoutDashboard, LogOut, Mail, RefreshCw,
  ShieldCheck, Trophy, UserRound, Users, Vote,
} from "lucide-react";
import useTemporaryMessageState from "./useTemporaryMessageState";
import "./StudentDashboard.css";
import "./StudentDashboardRefinements.css";

const API_BASE = (import.meta.env.VITE_API_BASE || `${window.location.protocol}//${window.location.hostname}:5000/api`).replace(/\/+$/, "");

async function apiFetch(path, init = {}) {
  const method = String(init.method || "GET").toUpperCase();
  const headers = new Headers(init.headers || {});
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) headers.set("X-Requested-With", "XMLHttpRequest");
  const response = await fetch(`${API_BASE}${path}`, { ...init, headers, credentials: "include" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message || "Request failed.");
  return data;
}

function formatDate(value, options) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString(undefined, options);
}
function dateValue(value) { const time = new Date(value || 0).getTime(); return Number.isNaN(time) ? 0 : time; }
function isOfficiallyClosed(election) {
  const closingTime = dateValue(election?.closes_at);
  return election?.status === "CLOSED" && closingTime > 0 && closingTime <= Date.now();
}
function candidateLabel(candidate) { return candidate?.name || candidate?.usn || "Approved candidate"; }
function candidateInitials(candidate) {
  return candidateLabel(candidate).split(" ").filter(Boolean).slice(0, 2).map((word) => word[0]).join("").toUpperCase();
}
function candidatePhoto(candidate) { return candidate?.photo_url || candidate?.photo || candidate?.image_url || ""; }

function EmptyState({ icon: Icon, title, children }) {
  return <div className="student-empty-state"><span className="student-empty-state__icon"><Icon size={24} aria-hidden="true" /></span><h3>{title}</h3><p>{children}</p></div>;
}

function ResultCandidate({ candidate, isWinner, isTie }) {
  const photo = candidatePhoto(candidate);
  const percentage = candidate?.vote_percentage ?? candidate?.percentage;
  return <article className={`student-result-candidate ${isWinner ? "is-winner" : ""}`}>
    <div className="student-result-candidate__identity">
      <span className="student-person-avatar" aria-hidden="true">{photo ? <img src={photo} alt="" /> : candidateInitials(candidate)}</span>
      <div><strong>{candidateLabel(candidate)}</strong><span>{candidate?.usn ? `USN: ${candidate.usn}` : "Approved candidate"}</span></div>
    </div>
    <div className="student-result-candidate__meta">
      <span className="student-symbol" title={candidate?.symbol?.label || "Election symbol"}>{candidate?.symbol?.glyph || "◌"}</span>
      <div className="student-result-candidate__votes"><strong>{candidate?.vote_count ?? "—"}</strong><span>votes</span>{percentage !== undefined && percentage !== null && <small>{percentage}%</small>}</div>
      {isWinner && <span className="student-winner-tag"><Trophy size={13} aria-hidden="true" />{isTie ? "Tied winner" : "Winner"}</span>}
    </div>
  </article>;
}

export default function StudentDashboard({ currentUser, onLogout }) {
  const [activePage, setActivePage] = useState("overview");
  const [profile, setProfile] = useState(null);
  const [statistics, setStatistics] = useState(null);
  const [elections, setElections] = useState([]);
  const [history, setHistory] = useState([]);
  const [electionResults, setElectionResults] = useState({});
  const [selectedCandidates, setSelectedCandidates] = useState({});
  const [loading, setLoading] = useState(true);
  const [resultsRefreshing, setResultsRefreshing] = useState(false);
  const [message, setMessage] = useTemporaryMessageState("");
  const [error, setError] = useTemporaryMessageState("");
  const [submittingElectionId, setSubmittingElectionId] = useState(null);
  const [voteConfirmation, setVoteConfirmation] = useState(null);

  const studentName = profile?.full_name || currentUser?.full_name || "Student";
  const initials = useMemo(() => studentName.split(" ").filter(Boolean).slice(0, 2).map((word) => word[0]).join("").toUpperCase(), [studentName]);
  const menuItems = [
    { id: "overview", label: "Overview", icon: LayoutDashboard },
    { id: "elections", label: "Available Elections", icon: Vote },
    { id: "history", label: "Election History", icon: History },
    { id: "results", label: "Election Results", icon: Trophy },
    { id: "profile", label: "My Profile", icon: UserRound },
  ];
  const activeItem = menuItems.find((item) => item.id === activePage);
  const confirmationElection = voteConfirmation ? elections.find((election) => election.id === voteConfirmation.electionId) : null;
  const activeElections = useMemo(() => elections.filter((election) => election.status === "OPEN"), [elections]);
  const completedElections = useMemo(() => elections.filter(isOfficiallyClosed).sort((left, right) => dateValue(right.closes_at) - dateValue(left.closes_at)), [elections]);
  const historyItems = useMemo(() => {
    const participation = new Map(history.map((item) => [item.election_id, item]));
    return elections
      .filter((election) => isOfficiallyClosed(election) || participation.has(election.id) || election.has_participated)
      .map((election) => {
        const participationRecord = participation.get(election.id);
        return {
          ...election,
          participatedAt: participationRecord?.participated_at,
          participated: Boolean(participationRecord || election.has_participated),
        };
      })
      .sort((left, right) => {
        if (left.participated !== right.participated) return left.participated ? -1 : 1;
        return dateValue(right.participatedAt || right.closes_at) - dateValue(left.participatedAt || left.closes_at);
      });
  }, [elections, history]);

  async function loadClosedElectionResults(closedElections, signal) {
    if (!closedElections.length) { setElectionResults({}); return; }
    const requests = await Promise.allSettled(closedElections.map((election) => apiFetch(`/student/elections/${election.id}/results`, { signal })));
    if (signal?.aborted) return;
    const officialResults = {};
    requests.forEach((request, index) => {
      const result = request.status === "fulfilled" ? request.value.result : null;
      // Only a server response for an explicitly closed election is accepted.
      // Winners are never determined in this frontend.
      if (result?.election?.status === "CLOSED") officialResults[closedElections[index].id] = result;
    });
    setElectionResults(officialResults);
  }

  async function loadDashboard(signal) {
    setLoading(true); setError("");
    try {
      const [dashboardResult, electionsResult, historyResult] = await Promise.allSettled([
        apiFetch("/student/dashboard", { signal }), apiFetch("/student/elections", { signal }), apiFetch("/student/voting-history", { signal }),
      ]);
      if (signal?.aborted) return;
      const unavailable = [];
      if (dashboardResult.status === "fulfilled") { setProfile(dashboardResult.value.profile || null); setStatistics(dashboardResult.value.statistics || null); } else unavailable.push("profile and statistics");
      if (historyResult.status === "fulfilled") setHistory(Array.isArray(historyResult.value.history) ? historyResult.value.history : []); else unavailable.push("election history");
      if (electionsResult.status === "fulfilled") {
        const nextElections = Array.isArray(electionsResult.value.elections) ? electionsResult.value.elections : [];
        setElections(nextElections);
        await loadClosedElectionResults(nextElections.filter(isOfficiallyClosed).sort((left, right) => dateValue(right.closes_at) - dateValue(left.closes_at)), signal);
      } else unavailable.push("eligible elections");
      if (unavailable.length) setError(`Some information could not be loaded (${unavailable.join(", ")}). Available sections are still usable.`);
    } finally { if (!signal?.aborted) setLoading(false); }
  }

  useEffect(() => {
    const controller = new AbortController();
    const requestId = window.setTimeout(() => { void loadDashboard(controller.signal); }, 0);
    return () => { window.clearTimeout(requestId); controller.abort(); };
    // The authenticated dashboard is loaded when this view mounts.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function refreshResults() {
    setResultsRefreshing(true); setError("");
    try {
      const response = await apiFetch("/student/elections");
      const nextElections = Array.isArray(response.elections) ? response.elections : [];
      setElections(nextElections);
      await loadClosedElectionResults(nextElections.filter(isOfficiallyClosed).sort((left, right) => dateValue(right.closes_at) - dateValue(left.closes_at)));
      setMessage("Official election results refreshed.");
    } catch (requestError) { setError(requestError.message || "Official election results could not be refreshed."); }
    finally { setResultsRefreshing(false); }
  }

  function handleVote(election) {
    const candidate = (election.candidates || []).find((item) => item.id === Number(selectedCandidates[election.id]));
    if (!candidate) { setError("Choose one approved candidate before submitting your vote."); return; }
    setError(""); setMessage(""); setVoteConfirmation({ electionId: election.id, candidate });
  }
  async function submitVote(election) {
    const candidate = (election.candidates || []).find((item) => item.id === Number(selectedCandidates[election.id]));
    if (!candidate) return;
    setSubmittingElectionId(election.id); setError(""); setMessage("");
    try {
      const result = await apiFetch(`/student/elections/${election.id}/vote`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ candidate_id: candidate.id }) });
      setMessage(result.message || "Your vote has been recorded successfully."); setVoteConfirmation(null); await loadDashboard(); setActivePage("history");
    } catch (requestError) { setError(requestError.message || "Your vote could not be recorded."); }
    finally { setSubmittingElectionId(null); }
  }

  const profileFields = [["USN", profile?.usn], ["Email", profile?.email || currentUser?.email], ["Department", profile?.branch_name || profile?.branch_code], ["Semester", profile?.semester], ["Academic year", profile?.academic_year], ["Admission year", profile?.admission_year]];

  return <div className="student-layout">
    <aside className="student-sidebar">
      <div className="student-brand"><div className="student-brand-logo" aria-hidden="true">U</div><div><strong>UBDTCE</strong><span>SECURE E-VOTING</span></div></div>
      <div className="student-profile-chip"><div className="student-avatar">{initials || "S"}</div><div><strong>{studentName}</strong><span>Student portal</span></div></div>
      <p className="student-nav-label">STUDENT MENU</p>
      <nav className="student-nav" aria-label="Student dashboard navigation">{menuItems.map((item) => { const Icon = item.icon; return <button key={item.id} type="button" className={`student-nav-item ${activePage === item.id ? "active" : ""}`} onClick={() => setActivePage(item.id)}><Icon size={18} aria-hidden="true" /><span>{item.label}</span></button>; })}</nav>
      <div className="student-sidebar-bottom"><div className="student-sidebar-security"><ShieldCheck size={15} aria-hidden="true" /> Secure student session</div><button type="button" className="student-logout" onClick={onLogout}><LogOut size={17} aria-hidden="true" /> Sign out</button></div>
    </aside>
    <main className="student-main">
      <header className="student-topbar"><div><p className="student-breadcrumb">UBDTCE / STUDENT PORTAL</p><h1>{activeItem?.label || "Overview"}</h1></div><div className="student-topbar-user"><span>Signed in as student</span><div className="student-topbar-avatar">{initials || "S"}</div></div></header>
      <div className="student-content">
        {error && <p className="student-notice student-notice--error" role="alert">{error}</p>}
        {message && <p className="student-notice student-notice--success" role="status">{message}</p>}
        {loading ? <section className="student-loading-card" aria-live="polite"><span className="student-loading-spinner" />Loading your student dashboard…</section> : <>
          {activePage === "overview" && <section className="student-overview">
            <div className="student-welcome"><span className="student-eyebrow">STUDENT DASHBOARD</span><h2>Welcome back, {studentName}</h2><p>Track your eligible elections, participation record, and officially released results from one secure place.</p><button type="button" className="student-welcome-action" onClick={() => setActivePage("elections")}>View available elections <ChevronRight size={16} aria-hidden="true" /></button></div>
            <div className="student-overview-profile"><div className="student-overview-profile__heading"><span className="student-person-avatar student-person-avatar--large">{initials || "S"}</span><div><span>STUDENT PROFILE</span><h3>{studentName}</h3><p>{profile?.branch_name || "Department details unavailable"}</p></div></div><dl className="student-quick-profile"><div><dt>USN</dt><dd>{profile?.usn || "—"}</dd></div><div><dt>Semester</dt><dd>{profile?.semester || "—"}</dd></div><div><dt>Academic year</dt><dd>{profile?.academic_year || "—"}</dd></div></dl><button type="button" className="student-text-button" onClick={() => setActivePage("profile")}>View profile <ChevronRight size={15} aria-hidden="true" /></button></div>
            <div className="student-stat-grid"><article className="student-stat-card"><span className="student-stat-card__icon is-blue"><Vote size={20} aria-hidden="true" /></span><div><span>Eligible elections</span><strong>{statistics?.eligible_elections ?? 0}</strong><small>Total elections available to you</small></div></article><article className="student-stat-card"><span className="student-stat-card__icon is-green"><CheckCircle2 size={20} aria-hidden="true" /></span><div><span>Votes recorded</span><strong>{statistics?.participated_elections ?? 0}</strong><small>Your confirmed participation</small></div></article><article className="student-stat-card"><span className="student-stat-card__icon is-gold"><Clock3 size={20} aria-hidden="true" /></span><div><span>Active elections</span><strong>{statistics?.active_elections ?? 0}</strong><small>Ballots currently accepting votes</small></div></article></div>
            <div className="student-overview-grid"><article className="student-panel student-active-election"><div className="student-panel__heading"><div><span className="student-panel__eyebrow">CURRENT ACTIVITY</span><h3>Active election</h3></div><span className="student-status-badge is-open">Live</span></div>{activeElections[0] ? <><h4>{activeElections[0].title}</h4><p>{activeElections[0].description || "An eligible ballot is open for your participation."}</p><div className="student-date-line"><CalendarDays size={16} aria-hidden="true" /><span>Closes {formatDate(activeElections[0].closes_at)}</span></div><button type="button" className="student-primary-button" onClick={() => setActivePage("elections")}>{activeElections[0].has_participated ? "Review ballot status" : "Review ballot"} <ChevronRight size={16} aria-hidden="true" /></button></> : <EmptyState icon={CalendarDays} title="No active ballot">There are no eligible elections accepting votes at the moment.</EmptyState>}</article><article className="student-panel student-activity-panel"><div className="student-panel__heading"><div><span className="student-panel__eyebrow">YOUR ACTIVITY</span><h3>Election summary</h3></div><BarChart3 size={20} aria-hidden="true" /></div><div className="student-activity-list"><div><span>Completed eligible elections</span><strong>{completedElections.length}</strong></div><div><span>Participation recorded</span><strong>{historyItems.filter((item) => item.participated).length}</strong></div><div><span>Official result records available</span><strong>{Object.keys(electionResults).length}</strong></div></div><button type="button" className="student-text-button" onClick={() => setActivePage("history")}>Open election history <ChevronRight size={15} aria-hidden="true" /></button></article></div>
          </section>}
          {activePage === "elections" && <section className="student-page-card student-elections-page" aria-labelledby="available-elections-heading"><header className="student-page-header"><div><span className="student-panel__eyebrow">SECURE BALLOT</span><h2 id="available-elections-heading">Available elections</h2><p>Only elections you are eligible for and that are currently open are shown here. Your selection is never saved until you confirm your vote.</p></div><div className="student-page-count"><strong>{activeElections.length}</strong><span>open now</span></div></header>{activeElections.length === 0 ? <EmptyState icon={Vote} title="No elections are open for voting">When an eligible election opens, its ballot and approved candidates will appear here.</EmptyState> : <div className="student-election-list">{activeElections.map((election) => {
            const candidates = election.candidates || []; const selectedCandidateId = Number(selectedCandidates[election.id]); const isSubmitting = submittingElectionId === election.id;
            return <article key={election.id} className="student-election-card is-open"><header className="student-election-card__heading"><div><div className="student-card-labels"><span className="student-election-type">{election.election_type || "Election"}</span><span className="student-status-badge is-open">Voting open</span></div><h3>{election.title}</h3><p>{election.branch || "UBDTCE"}{election.election_type ? ` · ${election.election_type}` : ""}</p></div><span className="student-live-indicator">Live now</span></header>{election.description && <p className="student-election-description">{election.description}</p>}<dl className="student-election-dates"><div><dt>Starts</dt><dd>{formatDate(election.opens_at)}</dd></div><div><dt>Ends</dt><dd>{formatDate(election.closes_at)}</dd></div><div><dt>Status</dt><dd>{election.has_participated ? "Vote recorded" : "Ready to vote"}</dd></div></dl>{election.has_participated ? <div className="student-election-state is-success"><CheckCircle2 size={20} aria-hidden="true" /><div><strong>Participation recorded</strong><p>Your ballot remains secret. This election will move to Election Results only after an official result is available.</p></div></div> : candidates.length === 0 ? <div className="student-election-state is-warning"><Users size={20} aria-hidden="true" /><div><strong>Candidate list is being prepared</strong><p>No approved candidates are available on this ballot yet.</p></div></div> : <div className="student-ballot"><div className="student-ballot__heading"><div><span className="student-panel__eyebrow">SELECT ONE CANDIDATE</span><h4>Choose your preferred candidate</h4></div><p>You will be asked to confirm before the vote is submitted.</p></div><fieldset className="student-candidate-grid"><legend className="sr-only">Candidates for {election.title}</legend>{candidates.map((candidate) => { const photo = candidatePhoto(candidate); const isSelected = selectedCandidateId === candidate.id; return <label key={candidate.id} className={`student-candidate-option ${isSelected ? "is-selected" : ""}`}><input type="radio" name={`election-${election.id}`} value={candidate.id} checked={isSelected} onChange={() => setSelectedCandidates((previous) => ({ ...previous, [election.id]: candidate.id }))} /><span className="student-candidate-option__check" aria-hidden="true" /><span className="student-person-avatar">{photo ? <img src={photo} alt="" /> : candidateInitials(candidate)}</span><span className="student-candidate-details"><strong>{candidateLabel(candidate)}</strong><small>{candidate.usn ? `USN: ${candidate.usn}` : "Approved candidate"}</small>{candidate.manifesto && <em>{candidate.manifesto}</em>}</span><span className="student-symbol" title={candidate.symbol?.label || "Election symbol"}>{candidate.symbol?.glyph || "◌"}</span></label>; })}</fieldset><button type="button" className="student-primary-button student-cast-vote" disabled={!selectedCandidateId || isSubmitting} onClick={() => handleVote(election)}>{isSubmitting ? "Submitting your vote…" : selectedCandidateId ? "Review and cast vote" : "Select a candidate to continue"}<ChevronRight size={16} aria-hidden="true" /></button></div>}</article>;
          })}</div>}</section>}
          {activePage === "history" && <section className="student-page-card" aria-labelledby="election-history-heading">
            <header className="student-page-header">
              <div><span className="student-panel__eyebrow">PARTICIPATION RECORD</span><h2 id="election-history-heading">Election history</h2><p>This record shows only whether you participated. It never reveals a candidate choice or another student’s voting information.</p></div>
              <History size={28} aria-hidden="true" />
            </header>
            {historyItems.length === 0 ? <EmptyState icon={History} title="No election records yet">Your recorded participation and closed eligible elections will appear here.</EmptyState> : <div className="student-history-records">
              {historyItems.map((item) => <article key={item.id} className="student-history-card">
                <header className="student-history-card__header">
                  <div className="student-history-card__title"><div className="student-card-labels"><span className="student-election-type">{item.election_type || "Election"}</span>{item.branch && <span className="student-history-branch">{item.branch}</span>}</div><h3>{item.title}</h3>{item.description && <p>{item.description}</p>}</div>
                  <div className="student-history-card__status"><span className={`student-status-badge ${item.participated ? "is-voted" : "is-muted"}`}>{item.participated ? "Vote cast" : "Not participated"}</span>{item.participatedAt && <small>Vote cast {formatDate(item.participatedAt, { dateStyle: "medium", timeStyle: "short" })}</small>}</div>
                </header>
                <div className="student-history-card__schedule">
                  <div><span className="student-history-schedule-icon is-open"><CalendarDays size={17} aria-hidden="true" /></span><div><small>Opened</small><strong>{formatDate(item.opens_at, { dateStyle: "medium", timeStyle: "short" })}</strong></div></div>
                  <div><span className="student-history-schedule-icon is-closed"><Clock3 size={17} aria-hidden="true" /></span><div><small>Closed</small><strong>{formatDate(item.closes_at, { dateStyle: "medium", timeStyle: "short" })}</strong></div></div>
                </div>
              </article>)}
            </div>}
          </section>}
          {activePage === "results" && <section className="student-page-card student-results-page" aria-labelledby="election-results-heading"><header className="student-page-header"><div><span className="student-panel__eyebrow">OFFICIAL ELECTION OUTCOMES</span><h2 id="election-results-heading">Election results</h2><p>Results are displayed only when the existing backend returns an official result for an election that is closed. Ongoing and upcoming elections are never included.</p></div><button type="button" className="student-refresh-button" onClick={() => void refreshResults()} disabled={resultsRefreshing}>{resultsRefreshing ? <span className="student-loading-spinner" /> : <RefreshCw size={16} aria-hidden="true" />}{resultsRefreshing ? "Refreshing" : "Refresh results"}</button></header>{completedElections.length === 0 ? <EmptyState icon={Trophy} title="No closed election results">Official results will appear here after an eligible election has closed and the backend makes its final result available.</EmptyState> : <div className="student-results-list">{completedElections.map((election) => { const result = electionResults[election.id]; const winnerIds = new Set((result?.winners || []).map((candidate) => candidate.id)); return <article key={election.id} className="student-result-card"><header className="student-result-card__header"><div><div className="student-card-labels"><span className="student-election-type">{election.election_type || "Election"}</span><span className="student-status-badge is-closed">Closed</span></div><h3>{election.title}</h3><p><CalendarDays size={15} aria-hidden="true" /> Closed {formatDate(election.closes_at)}</p></div>{result ? <span className="student-results-declared"><Award size={16} aria-hidden="true" /> Election Results Declared</span> : <span className="student-status-badge is-muted">Awaiting official data</span>}</header>{result ? <><div className="student-result-summary"><div><span>{result.is_tie ? "TIED RESULT" : "OFFICIAL WINNER"}</span><strong>{result.is_tie ? "A tie has been declared" : candidateLabel(result.winners?.[0])}</strong><p>{result.is_tie ? "The backend identified multiple candidates with the official leading result." : "Winner information is provided by the election result service."}</p></div><dl><div><dt>Ballots counted</dt><dd>{result.ballot_count ?? "—"}</dd></div><div><dt>Turnout</dt><dd>{result.turnout_percentage !== undefined ? `${result.turnout_percentage}%` : "—"}</dd></div></dl></div><div className="student-result-candidates">{(result.candidates || []).map((candidate) => <ResultCandidate key={candidate.id} candidate={candidate} isWinner={winnerIds.has(candidate.id)} isTie={Boolean(result.is_tie)} />)}</div></> : <div className="student-result-unavailable"><ShieldCheck size={21} aria-hidden="true" /><div><strong>Official results are not currently available</strong><p>This portal will show verified result data only after it is released by the existing election backend.</p></div></div>}</article>; })}</div>}</section>}
          {activePage === "profile" && <section className="student-profile-page" aria-labelledby="my-profile-heading"><header className="student-profile-hero"><span className="student-person-avatar student-person-avatar--hero">{initials || "S"}</span><div><span className="student-panel__eyebrow">STUDENT ACCOUNT</span><h2 id="my-profile-heading">{studentName}</h2><p>{profile?.email || currentUser?.email || "Email not available"}</p></div><span className={`student-status-badge ${profile?.is_active ? "is-voted" : "is-muted"}`}>{profile?.is_active ? "Active account" : "Account status unavailable"}</span></header><div className="student-profile-details-card"><div className="student-panel__heading"><div><span className="student-panel__eyebrow">PROFILE INFORMATION</span><h3>Academic details</h3></div><GraduationCap size={24} aria-hidden="true" /></div><dl className="student-profile-grid">{profileFields.map(([label, value]) => <div key={label}><dt>{label === "Email" ? <Mail size={15} aria-hidden="true" /> : label === "Department" ? <BookOpen size={15} aria-hidden="true" /> : null}{label}</dt><dd>{value || "—"}</dd></div>)}</dl></div></section>}
        </>}
        <footer className="student-footer"><span>UBDTCE Secure E-Voting System</span><span>Student Portal</span></footer>
      </div>
    </main>
    {voteConfirmation && confirmationElection && <div className="student-vote-dialog-backdrop" role="presentation"><section className="student-vote-dialog" role="dialog" aria-modal="true" aria-labelledby="vote-confirmation-title"><span className="student-panel__eyebrow">FINAL CONFIRMATION</span><h2 id="vote-confirmation-title">Cast your vote?</h2><p>You are about to submit a vote in <strong>{confirmationElection.title}</strong>. This action cannot be undone.</p><div className="student-vote-dialog__choice"><span className="student-symbol">{voteConfirmation.candidate.symbol?.glyph || "◌"}</span><div><strong>{candidateLabel(voteConfirmation.candidate)}</strong><span>{voteConfirmation.candidate.usn ? `USN: ${voteConfirmation.candidate.usn}` : "Approved candidate"}</span></div></div><div className="student-vote-dialog__actions"><button type="button" className="student-secondary-button" disabled={submittingElectionId === confirmationElection.id} onClick={() => setVoteConfirmation(null)}>Go back</button><button type="button" className="student-primary-button" disabled={submittingElectionId === confirmationElection.id} onClick={() => submitVote(confirmationElection)}>{submittingElectionId === confirmationElection.id ? "Submitting…" : "Yes, cast my vote"}</button></div></section></div>}
  </div>;
}
