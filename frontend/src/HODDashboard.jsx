import { useEffect, useMemo, useRef, useState } from "react";
import useTemporaryMessageState from "./useTemporaryMessageState";
import "./HODDashboard.css";

const ROOT_API_BASE = (
  import.meta.env.VITE_API_BASE ||
  `${window.location.protocol}//${window.location.hostname}:5000/api`
).replace(/\/+$/, "");
const API_BASE = `${ROOT_API_BASE}/hod`;

const admissionYears = Array.from({ length: 27 }, (_, index) => 2022 + index);
const defaultAdmissionYear = String(
  Math.min(2048, Math.max(2022, new Date().getFullYear()))
);

const semesters = [1, 2, 3, 4, 5, 6, 7, 8];

async function readResponse(response) {
  const data = await response.json().catch(() => ({}));

  if (!response.ok) {
    throw new Error(
      data.message || `Request failed (${response.status}).`
    );
  }

  return data;
}

function formatElectionDate(value) {
  return value ? new Date(value).toLocaleString() : "—";
}

function hasFinalResult(election) {
  if (election?.status === "CLOSED") return true;
  if (election?.status !== "OPEN") return false;

  const closesAt = Date.parse(election.closes_at);
  return Number.isFinite(closesAt) && closesAt <= Date.now();
}

function candidateInitials(candidate) {
  const label = candidate.name || candidate.usn || "Candidate";
  return label
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0])
    .join("")
    .toUpperCase();
}

export default function HODDashboard({ currentUser, onLogout }) {
  const [activePage, setActivePage] = useState("overview");
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const [students, setStudents] = useState([]);
  const [studentLoading, setStudentLoading] = useState(false);
  const [studentListError, setStudentListError] = useTemporaryMessageState("");
  const [studentError, setStudentError] = useTemporaryMessageState("");
  const [studentMessage, setStudentMessage] = useTemporaryMessageState("");

  const [studentSearch, setStudentSearch] = useState("");
  const [filterYear, setFilterYear] = useState("");
  const [filterAcademicYear, setFilterAcademicYear] = useState("");
  const [filterSemester, setFilterSemester] = useState("");
  const [selectedStudents, setSelectedStudents] = useState([]);
  const [selectedStudentDetails, setSelectedStudentDetails] = useState({});
  const [studentPage, setStudentPage] = useState(1);
  const [studentPagination, setStudentPagination] = useState(null);

  const [studentForm, setStudentForm] = useState({
    name: "",
    usn: "",
    email: "",
    semester: "",
    admission_year: "",
    academic_year: "",
  });

  const [studentSubmitting, setStudentSubmitting] = useState(false);
  const [studentActionBusy, setStudentActionBusy] = useState(false);
  const [individualAddMessage, setIndividualAddMessage] = useTemporaryMessageState("");

  const [importYear, setImportYear] = useState(defaultAdmissionYear);
  const [importAcademicYear, setImportAcademicYear] = useState("");
  const [importSemester, setImportSemester] = useState("");
  const [importFile, setImportFile] = useState(null);
  const [importMessage, setImportMessage] = useTemporaryMessageState("");
  const [importing, setImporting] = useState(false);
  const [importPreview, setImportPreview] = useState(null);
  const [elections, setElections] = useState([]);
  const [electionsLoading, setElectionsLoading] = useState(false);
  const [electionError, setElectionError] = useTemporaryMessageState("");
  const [electionMessage, setElectionMessage] = useTemporaryMessageState("");
  const [electionForm, setElectionForm] = useState({
    title: "", description: "", election_type: "CR", admission_year: "", academic_year: "", semester: "", duration_minutes: "30",
  });
  const [electionAvailability, setElectionAvailability] = useState({
    key: "", available: null, message: "",
  });
  const [electionAvailabilityNotice, setElectionAvailabilityNotice] = useTemporaryMessageState("");
  const [selectedElectionId, setSelectedElectionId] = useState("");
  const [candidates, setCandidates] = useState([]);
  const [candidateUsn, setCandidateUsn] = useState("");
  const [candidateManifesto, setCandidateManifesto] = useState("");
  const [candidateSymbols, setCandidateSymbols] = useState([]);
  const [candidateSymbolKey, setCandidateSymbolKey] = useState("book");
  const [overview, setOverview] = useState(null);
  const [result, setResult] = useState(null);
  const [resultLoading, setResultLoading] = useState(false);
  const [electionActionKey, setElectionActionKey] = useState("");
  const resultRequestId = useRef(0);
  const menuItems = [
    { id: "overview", icon: "▦", label: "Overview" },
    { id: "students", icon: "♙", label: "Student Management" },
    { id: "registered-students", icon: "▤", label: "Registered Students" },
    { id: "elections", icon: "◷", label: "Branch Elections" },
    { id: "candidates", icon: "♧", label: "Candidates" },
    { id: "results", icon: "▥", label: "Election Results" },
  ];

  const activeItem = menuItems.find(
    (item) => item.id === activePage
  );
  const electionGroups = useMemo(() => ({
    ongoing: elections.filter((election) => election.status === "OPEN"),
    upcoming: elections.filter((election) => ["DRAFT", "SCHEDULED"].includes(election.status)),
    // A server-side result request closes an elapsed OPEN election atomically
    // before calculating its result. Include it here so that path is actually
    // reachable from the HOD Results page.
    closed: elections.filter(hasFinalResult),
  }), [elections]);
  const representativeElectionSelected = ["CR", "FR"].includes(electionForm.election_type);
  const electionAvailabilityKey = (
    representativeElectionSelected
    && electionForm.admission_year
    && electionForm.academic_year
    && electionForm.semester
      ? [
        electionForm.election_type,
        electionForm.admission_year,
        electionForm.academic_year,
        electionForm.semester,
      ].join(":")
      : ""
  );
  const electionAvailabilityChecking = (
    Boolean(electionAvailabilityKey)
    && electionAvailability.key !== electionAvailabilityKey
  );
  const annualElectionUnavailable = (
    Boolean(electionAvailabilityKey)
    && electionAvailability.key === electionAvailabilityKey
    && electionAvailability.available === false
  );

  useEffect(() => {
    if (!electionAvailabilityKey) {
      setElectionAvailabilityNotice("");
      return undefined;
    }

    const controller = new AbortController();
    const [election_type, admission_year, academic_year] = electionAvailabilityKey.split(":");
    setElectionAvailabilityNotice(`Checking ${election_type} election availability…`);

    async function checkElectionAvailability() {
      try {
        const params = new URLSearchParams({ election_type, admission_year, academic_year });
        const data = await readResponse(await fetch(
          `${API_BASE}/elections/availability?${params.toString()}`,
          {
            credentials: "include",
            signal: controller.signal,
            headers: { "X-Requested-With": "XMLHttpRequest" },
          },
        ));
        if (!controller.signal.aborted) {
          setElectionAvailability({
            key: electionAvailabilityKey,
            available: data.available !== false,
            message: data.message || "",
          });
          setElectionAvailabilityNotice(data.available === false ? (data.message || "") : "");
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          const message = error.message || "Could not check election availability.";
          setElectionAvailability({
            key: electionAvailabilityKey,
            available: null,
            message,
          });
          setElectionAvailabilityNotice(message);
        }
      }
    }

    void checkElectionAvailability();
    return () => controller.abort();
  }, [electionAvailabilityKey, setElectionAvailabilityNotice]);
  const fullName = currentUser?.full_name || "Department Head";

  const initials = fullName
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0])
    .join("")
    .toUpperCase();

  const visibleStudents = useMemo(() => {
    return students.filter((student) => {
      const yearMatches =
        !filterYear ||
        String(student.admission_year || "") === String(filterYear);
      const academicYearMatches =
        !filterAcademicYear ||
        (filterAcademicYear === "null"
          ? student.academic_year === null
          : String(student.academic_year ?? "") === String(filterAcademicYear));

      const semesterMatches =
        !filterSemester ||
        String(student.semester) === String(filterSemester);

      const search = studentSearch.trim().toLowerCase();

      const searchMatches =
        !search ||
        String(student.name || "").toLowerCase().includes(search) ||
        String(student.usn || "").toLowerCase().includes(search) ||
        String(student.email || "").toLowerCase().includes(search);

      return yearMatches && academicYearMatches && semesterMatches && searchMatches;
    });
  }, [students, filterYear, filterAcademicYear, filterSemester, studentSearch]);

  const allVisibleSelected =
    visibleStudents.length > 0 &&
    visibleStudents.every((student) =>
      selectedStudents.includes(student.id)
    );

  const selectedUnactivatedStudentIds = selectedStudents.filter((studentId) => {
    const student = selectedStudentDetails[studentId];
    return student?.is_active && !student?.is_activated;
  });

  useEffect(() => {
    let cancelled = false;
    async function loadCandidateSymbols() {
      try {
        const data = await readResponse(await fetch(`${ROOT_API_BASE}/candidate-symbols`, {
          credentials: "include",
          headers: { "X-Requested-With": "XMLHttpRequest" },
        }));
        if (!cancelled) {
          const symbols = Array.isArray(data.symbols) ? data.symbols : [];
          setCandidateSymbols(symbols);
          if (symbols.length) {
            setCandidateSymbolKey((current) => (
              symbols.some((symbol) => symbol.key === current)
                ? current
                : symbols[0].key
            ));
          }
        }
      } catch (error) {
        if (!cancelled) setElectionError(error.message || "Could not load approved symbols.");
      }
    }
    void loadCandidateSymbols();
    return () => { cancelled = true; };
  }, [setElectionError]);

  async function loadStudents(signal) {
  setStudentLoading(true);
  setStudentListError("");

  try {
    const params = new URLSearchParams();

    params.set("page", String(studentPage));
    params.set("per_page", "25");

    if (studentSearch.trim()) {
      params.set("search", studentSearch.trim());
    }

    if (filterSemester) {
      params.set("semester", filterSemester);
    }

    if (filterYear) {
      params.set("admission_year", filterYear);
    }
    if (filterAcademicYear) {
      params.set("academic_year", filterAcademicYear);
    }

    const response = await fetch(
      `${API_BASE}/students?${params.toString()}`,
      {
        method: "GET",
        credentials: "include",
        signal,
        headers: {
          "X-Requested-With": "XMLHttpRequest",
        },
      }
    );

    const data = await readResponse(response);

    if (signal?.aborted) return;
    setStudents(data.students || []);
    setStudentPagination(data.pagination || null);
    setSelectedStudentDetails((previous) => {
      const next = { ...previous };
      (data.students || []).forEach((student) => {
        next[student.id] = {
          is_active: student.is_active,
          is_activated: student.is_activated,
        };
      });
      return next;
    });
  } catch (error) {
    if (error.name === "AbortError" || signal?.aborted) return;
    setStudentListError(
      error.message === "Failed to fetch"
        ? "Cannot connect to Flask. Check that the backend is running."
        : error.message
    );
  } finally {
    if (!signal?.aborted) setStudentLoading(false);
  }
}

  useEffect(() => {
    if (activePage === "registered-students") {
      const controller = new AbortController();
      // Fetching starts an asynchronous state update; it is not a synchronous effect update.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      void loadStudents(controller.signal);
      return () => controller.abort();
    }
    return undefined;
    // loadStudents intentionally uses the listed query values.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activePage, studentSearch, filterSemester, filterYear, filterAcademicYear, studentPage]);

  useEffect(() => {
    if (activePage !== "overview") return undefined;

    let cancelled = false;
    async function loadOverview() {
      try {
        const data = await readResponse(await fetch(`${API_BASE}/dashboard`, {
          credentials: "include",
          headers: { "X-Requested-With": "XMLHttpRequest" },
        }));
        if (!cancelled) setOverview(data.statistics || null);
      } catch {
        if (!cancelled) setOverview(null);
      }
    }

    void loadOverview();
    return () => { cancelled = true; };
  }, [activePage]);

  async function loadHodElections() {
    setElectionsLoading(true);
    setElectionError("");
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections`, {
        credentials: "include",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      }));
      const nextElections = Array.isArray(data.elections) ? data.elections : [];
      setElections(nextElections);
      if (!selectedElectionId && nextElections.length) setSelectedElectionId(String(nextElections[0].id));
      return nextElections;
    } catch (error) {
      setElectionError(error.message || "Could not load elections.");
      return [];
    } finally {
      setElectionsLoading(false);
    }
  }

  async function loadCandidates(electionId) {
    if (!electionId) {
      setCandidates([]);
      return;
    }
    setElectionError("");
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections/${electionId}/candidates`, {
        credentials: "include",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      }));
      setCandidates(Array.isArray(data.candidates) ? data.candidates : []);
    } catch (error) {
      setElectionError(error.message || "Could not load candidates.");
    }
  }

  async function handleCreateElection(event) {
    event.preventDefault();
    if (electionActionKey) return;
    if (annualElectionUnavailable) {
      setElectionError(electionAvailability.message || (
        `${electionForm.election_type} election already exists for this admission batch and academic year.`
      ));
      return;
    }
    setElectionActionKey("create");
    setElectionError("");
    setElectionMessage("");
    const requestBody = {
      title: electionForm.title,
      description: electionForm.description,
      election_type: electionForm.election_type,
      duration_minutes: Number(electionForm.duration_minutes),
    };
    requestBody.admission_year = Number(electionForm.admission_year);
    requestBody.academic_year = Number(electionForm.academic_year);
    requestBody.semester = Number(electionForm.semester);
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
        body: JSON.stringify(requestBody),
      }));
      setElectionMessage(data.message || "Election created as a draft.");
      setElectionForm({ title: "", description: "", election_type: "CR", admission_year: "", academic_year: "", semester: "", duration_minutes: "30" });
      await loadHodElections();
    } catch (error) {
      setElectionError(error.message || "Could not create the election.");
    } finally {
      setElectionActionKey("");
    }
  }

  async function handleCandidateSubmit(event) {
    event.preventDefault();
    if (electionActionKey) return;
    if (!selectedElectionId) {
      setElectionError("Select an election first.");
      return;
    }
    setElectionActionKey("candidate-create");
    setElectionError("");
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections/${selectedElectionId}/candidates`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
        body: JSON.stringify({
          usn: candidateUsn,
          manifesto: candidateManifesto,
          symbol_key: candidateSymbolKey,
        }),
      }));
      setElectionMessage(data.message || "Candidate registered.");
      setCandidateUsn("");
      setCandidateManifesto("");
      setCandidateSymbolKey(candidateSymbols[0]?.key || "book");
      await loadCandidates(selectedElectionId);
    } catch (error) {
      setElectionError(error.message || "Could not register candidate.");
    } finally {
      setElectionActionKey("");
    }
  }

  async function reviewCandidate(candidateId, action) {
    if (!selectedElectionId) return;
    if (electionActionKey) return;
    setElectionActionKey(`candidate-${candidateId}`);
    setElectionError("");
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections/${selectedElectionId}/candidates/${candidateId}/${action}`, {
        method: "POST",
        credentials: "include",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      }));
      setElectionMessage(data.message || "Candidate review saved.");
      await loadCandidates(selectedElectionId);
      await loadHodElections();
    } catch (error) {
      setElectionError(error.message || "Could not review candidate.");
    } finally {
      setElectionActionKey("");
    }
  }

  async function changeElectionStatus(electionId, action) {
    if (electionActionKey) return;
    setElectionActionKey(`election-${electionId}-${action}`);
    setElectionError("");
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections/${electionId}/${action}`, {
        method: "POST",
        credentials: "include",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      }));
      setElectionMessage(data.message || "Election updated.");
      await loadHodElections();
    } catch (error) {
      setElectionError(error.message || "Could not update election status.");
    } finally {
      setElectionActionKey("");
    }
  }

  async function loadResult(electionId) {
    const requestId = resultRequestId.current + 1;
    resultRequestId.current = requestId;
    setElectionError("");
    setResult(null);
    setResultLoading(true);
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections/${electionId}/results`, {
        credentials: "include",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      }));
      if (requestId !== resultRequestId.current) return;

      if (
        !data.result
        || Number(data.result.election?.id) !== Number(electionId)
      ) {
        throw new Error("The result service returned data for a different election.");
      }

      setResult(data.result);

      // The API atomically closes elapsed elections before reading their
      // aggregates. Refresh the directory so this election is thereafter
      // represented as CLOSED throughout the HOD portal.
      if (elections.some((election) => (
        Number(election.id) === Number(electionId)
        && election.status === "OPEN"
      ))) {
        await loadHodElections();
      }
    } catch (error) {
      if (requestId === resultRequestId.current) {
        setResult(null);
        setElectionError(error.message || "Could not load results.");
      }
    } finally {
      if (requestId === resultRequestId.current) setResultLoading(false);
    }
  }

  function changePage(page) {
    setActivePage(page);
    setSidebarOpen(false);
    setStudentMessage("");
    setStudentError("");

    if (page === "elections" || page === "candidates" || page === "results") {
      void (async () => {
        const nextElections = await loadHodElections();
        if (page === "results") {
          const firstClosedElection = nextElections.find(
            (election) => election.status === "CLOSED"
          );
          setResult(null);
          if (firstClosedElection) await loadResult(firstClosedElection.id);
        }
      })();
    }
  }

  function updateStudentForm(event) {
    const { name, value } = event.target;

    setStudentForm((previous) => ({
      ...previous,
      [name]: value,
    }));
  }

  async function handleAddStudent(event) {
    event.preventDefault();

    setStudentError("");
    setIndividualAddMessage("");
    setStudentSubmitting(true);

    try {
      const response = await fetch(`${API_BASE}/students`, {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
        },
        body: JSON.stringify(studentForm),
      });

      const data = await readResponse(response);

     setIndividualAddMessage(
  data.message || "Student registered successfully."
);

      setStudentForm({
        name: "",
        usn: "",
        email: "",
        semester: "",
        admission_year: "",
        academic_year: "",
      });

      await loadStudents();
    } catch (error) {
      setStudentError(
        error.message === "Failed to fetch"
          ? "Cannot connect to Flask. Check that the backend is running."
          : error.message
      );
    } finally {
      setStudentSubmitting(false);
    }
  }

  function toggleStudentSelection(studentId) {
    setSelectedStudents((previous) =>
      previous.includes(studentId)
        ? previous.filter((id) => id !== studentId)
        : [...previous, studentId]
    );
  }

  function toggleAllVisible() {
    if (allVisibleSelected) {
      setSelectedStudents((previous) =>
        previous.filter(
          (id) =>
            !visibleStudents.some((student) => student.id === id)
        )
      );
    } else {
      setSelectedStudents((previous) => [
        ...new Set([
          ...previous,
          ...visibleStudents.map((student) => student.id),
        ]),
      ]);
    }
  }

  async function handleImport() {
  if (importing) return;

  if (!importYear || !importAcademicYear || !importSemester || !importFile) {
    setImportMessage(
      "Select an admission year, academic year, semester and Excel/CSV file."
    );
    return;
  }

  const formData = new FormData();
  formData.append("file", importFile);
  formData.append("admission_year", importYear);
  formData.append("academic_year", importAcademicYear);
  formData.append("semester", importSemester);

  setImporting(true);
  setImportMessage("Uploading file for validation...");
  setImportPreview(null);

  try {
    const response = await fetch(
      `${API_BASE}/students/bulk-upload/preview`,
      {
        method: "POST",
        credentials: "include",
        headers: {
          "X-Requested-With": "XMLHttpRequest"
        },
        body: formData
      }
    );

    if (response.status === 429) {
      throw new Error(
        "Too many requests. Please wait one minute before trying again."
      );
    }

    const data = await response.json();

    if (!response.ok) {
      throw new Error(data.message || "File validation failed.");
    }

    setImportPreview(data);
  setImportMessage("");
  } catch (error) {
    setImportMessage(error.message || "Unable to validate the file.");
  } finally {
    setImporting(false);
  }
}


async function handleConfirmImport() {
  if (!importPreview || importPreview.valid_rows?.length === 0) {
    setImportMessage("There are no valid students to import.");
    return;
  }

  const validStudents = importPreview.valid_rows.map((student) => ({
    row: student.row,
    name: student.name,
    usn: student.usn,
    email: student.email
  }));

  const confirmed = window.confirm(
    `Import ${validStudents.length} valid student(s) into ${importPreview.branch}, Academic Year ${importAcademicYear}, Semester ${importSemester}, Admission Year ${importYear}?`
  );

  if (!confirmed) return;

  setImporting(true);
  setImportMessage("Registering students...");

  try {
    const response = await fetch(
      `${API_BASE}/students/bulk-upload/import`,
      {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest"
        },
        body: JSON.stringify({
          students: validStudents,
          admission_year: Number(importYear),
          academic_year: Number(importAcademicYear),
          semester: Number(importSemester),
        })
      }
    );

    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
      throw new Error(data.message || "Student import failed.");
    }

    setSelectedStudents([]);
    setImportPreview(null);
    setImportFile(null);
    setImportMessage(
      `Registration summary — submitted: ${data.submitted_count}; ` +
      `registered: ${data.registered_students}; conflicts: ${data.rejected_count}; ` +
      `invitations queued: ${data.activation_emails_queued}; ` +
      `pending delivery: ${data.activation_emails_pending ?? data.activation_emails_queued}; ` +
      `sent: ${data.activation_emails_sent ?? 0}; failed: ${data.activation_emails_failed ?? 0}.`
    );
    await loadStudents();

  } catch (error) {
    setImportMessage(error.message || "Unable to import students.");
  } finally {
    setImporting(false);
  }
}

 async function handleSingleStatusChange(student, nextStatus) {
  if (studentActionBusy) return;
  const action = nextStatus ? "activate" : "deactivate";

  const confirmed = window.confirm(
    `Are you sure you want to ${action} ${student.name} (${student.usn})?`
  );

  if (!confirmed) return;

  setStudentMessage("");
  setStudentListError("");
  setStudentActionBusy(true);

  try {
    const response = await fetch(
      `${API_BASE}/students/${student.id}/status`,
      {
        method: "PATCH",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest"
        },
        body: JSON.stringify({ is_active: nextStatus })
      }
    );

    const data = await response.json();

    if (!response.ok) {
      throw new Error(data.message || "Unable to update student status.");
    }

    setStudents((previous) =>
      previous.map((item) =>
        item.id === student.id
          ? { ...item, is_active: data.is_active }
          : item
      )
    );
    setSelectedStudentDetails((previous) => ({
      ...previous,
      [student.id]: { ...previous[student.id], is_active: data.is_active },
    }));

   setStudentMessage(data.message);

  } catch (error) {
    setStudentListError(error.message);
  } finally {
    setStudentActionBusy(false);
  }
}

  async function handleBulkStatusChange(nextStatus) {
  if (studentActionBusy) return;
  if (selectedStudents.length === 0) {
    setStudentMessage("Select students first.");
    return;
  }

  const action = nextStatus ? "activate" : "deactivate";

  const confirmed = window.confirm(
    `${action} ${selectedStudents.length} selected student(s)?`
  );

  if (!confirmed) return;

  setStudentMessage("");
  setStudentListError("");
  setStudentActionBusy(true);

  try {
    const response = await fetch(
      `${API_BASE}/students/bulk-status`,
      {
        method: "PATCH",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest"
        },
        body: JSON.stringify({
          student_ids: selectedStudents,
          is_active: nextStatus
        })
      }
    );

    const data = await response.json();

    if (!response.ok) {
      throw new Error(data.message || "Unable to update selected students.");
    }

    setStudents((previous) =>
      previous.map((student) =>
        selectedStudents.includes(student.id)
          ? { ...student, is_active: data.is_active }
          : student
      )
    );

    setSelectedStudents([]);
    setStudentMessage(data.message);
  } catch (error) {
    setStudentListError(error.message);
  } finally {
    setStudentActionBusy(false);
  }
}

  async function handleEditElection(election) {
    const title = window.prompt("Election title", election.title);
    if (title === null) return;
    const description = window.prompt("Election description", election.description || "");
    if (description === null) return;
    const durationValue = window.prompt("Duration in minutes", String(election.duration_minutes));
    if (durationValue === null) return;
    const durationMinutes = Number(durationValue);
    if (!title.trim() || !Number.isInteger(durationMinutes)) {
      setElectionError("Enter a valid title and duration.");
      return;
    }
    try {
      const data = await readResponse(await fetch(`${API_BASE}/elections/${election.id}`, {
        method: "PATCH",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
        },
        body: JSON.stringify({
          title: title.trim(),
          description: description.trim(),
          duration_minutes: durationMinutes,
        }),
      }));
      setElectionMessage(data.message || "Election updated successfully.");
      await loadHodElections();
    } catch (error) {
      setElectionError(error.message || "Could not update the election.");
    }
  }

  async function handleResendActivation(studentIds) {
    if (!studentIds.length || studentActionBusy) return;
    setStudentActionBusy(true);
    try {
      const endpoint = studentIds.length === 1
        ? `${API_BASE}/students/${studentIds[0]}/resend-activation`
        : `${API_BASE}/students/bulk-resend-activation`;
      const response = await fetch(endpoint, {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
        },
        body: studentIds.length === 1 ? undefined : JSON.stringify({ student_ids: studentIds }),
      });
      const data = await readResponse(response);
      setStudentMessage(data.message || "Activation invitation(s) queued.");
      setSelectedStudents([]);
      await loadStudents();
    } catch (error) {
      setStudentListError(error.message || "Could not queue activation invitations.");
    } finally {
      setStudentActionBusy(false);
    }
  }

  function changeStudentPage(nextPage) {
    const totalPages = studentPagination?.total_pages || 1;
    if (nextPage >= 1 && nextPage <= totalPages) {
      setStudentPage(nextPage);
    }
  }

  return (
    <div className="hod-layout">
      {sidebarOpen && (
        <button
          type="button"
          className="hod-sidebar-overlay"
          aria-label="Close navigation"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {/* SIDEBAR */}
      <aside className={`hod-sidebar ${sidebarOpen ? "open" : ""}`}>
        <div className="hod-brand">
          <div className="hod-brand-logo">U</div>

          <div className="hod-brand-text">
            <strong>UBDTCE</strong>
            <span>SECURE E-VOTING</span>
          </div>
        </div>

        <div className="hod-profile-card">
          <div className="hod-avatar">{initials || "H"}</div>

          <div className="hod-profile-info">
            <strong>{fullName}</strong>
            <span>Department Head</span>
          </div>
        </div>

        <div className="hod-nav-label">MAIN MENU</div>

        <nav className="hod-nav">
          {menuItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className={
                activePage === item.id
                  ? "hod-nav-item active"
                  : "hod-nav-item"
              }
              onClick={() => changePage(item.id)}
            >
              <span className="hod-nav-icon">{item.icon}</span>
              <span>{item.label}</span>

              {activePage === item.id && (
                <span className="hod-nav-indicator" />
              )}
            </button>
          ))}
        </nav>

        <div className="hod-sidebar-bottom">
          <button
            type="button"
            className="hod-logout"
            onClick={onLogout}
          >
            <span>↪</span>
            Sign out
          </button>
        </div>
      </aside>

      {/* MAIN CONTENT */}
      <main className="hod-main">
        {/* TOP BAR */}
        <header className="hod-topbar">
          <div className="hod-topbar-left">
            <button
              type="button"
              className="hod-menu-toggle"
              onClick={() => setSidebarOpen((open) => !open)}
              aria-label="Toggle navigation"
            >
              ☰
            </button>

            <div>
              <div className="hod-breadcrumb">
                UBDTCE <span>/</span> HOD PORTAL
              </div>

              <h1>{activeItem?.label || "Overview"}</h1>
            </div>
          </div>

          <div className="hod-topbar-right">
            <div className="hod-topbar-avatar">
              {initials || "H"}
            </div>
          </div>
        </header>

        <div className="hod-page-content">
          {/* OVERVIEW */}
          {activePage === "overview" && (
            <>
              <section className="hod-welcome">
                <div className="hod-welcome-content">
                  <span className="hod-eyebrow">
                    HOD DASHBOARD
                  </span>

                  <h2>Welcome back, {fullName}</h2>

                  <p>
                    Manage students and department elections
                    from your dashboard.
                  </p>
                </div>

                <div className="hod-welcome-art">
                  <div className="hod-art-circle">U</div>
                </div>
              </section>

              <section className="hod-section-heading">
                <div>
                  <h2>Overview</h2>
                  <p>Your department at a glance.</p>
                </div>
              </section>

              <section className="hod-stat-grid">
                <article className="hod-stat-card">
                  <div className="hod-stat-top">
                    <span>Total Students</span>
                    <span className="hod-stat-icon blue">♙</span>
                  </div>
                  <strong>{overview?.total_students ?? "—"}</strong>
                  <p>Registered students</p>
                </article>

                <article className="hod-stat-card">
                  <div className="hod-stat-top">
                    <span>Active Elections</span>
                    <span className="hod-stat-icon orange">◷</span>
                  </div>
                  <strong>{overview?.active_elections ?? "—"}</strong>
                  <p>Currently running</p>
                </article>

                <article className="hod-stat-card">
                  <div className="hod-stat-top">
                    <span>Completed Elections</span>
                    <span className="hod-stat-icon green">✓</span>
                  </div>
                  <strong>{overview?.completed_elections ?? "—"}</strong>
                  <p>Election history</p>
                </article>
              </section>

              <section className="hod-section-heading hod-quick-heading">
                <div>
                  <h2>Quick Access</h2>
                  <p>Choose a module to get started.</p>
                </div>
              </section>

              <section className="hod-quick-grid">
                <button
                  type="button"
                  className="hod-quick-card"
                  onClick={() => changePage("students")}
                >
                  <span className="hod-quick-icon blue">♙</span>
                  <strong>Manage Students</strong>
                  <p>Register students by bulk upload or individually.</p>
                  <span className="hod-quick-link">Open module →</span>
                </button>

                <button
                  type="button"
                  className="hod-quick-card"
                  onClick={() => changePage("registered-students")}
                >
                  <span className="hod-quick-icon purple">▤</span>
                  <strong>Registered Students</strong>
                  <p>View, filter, activate, and manage registered students.</p>
                  <span className="hod-quick-link">Open module →</span>
                </button>

                <button
                  type="button"
                  className="hod-quick-card"
                  onClick={() => changePage("elections")}
                >
                  <span className="hod-quick-icon orange">◷</span>
                  <strong>Manage Elections</strong>
                  <p>Create and manage CR, FR, and custom branch elections.</p>
                  <span className="hod-quick-link">Open module →</span>
                </button>
              </section>
            </>
          )}

          {/* STUDENT MANAGEMENT AND REGISTERED STUDENTS */}
          {(activePage === "students" || activePage === "registered-students") && (
            <section className="hod-students-module">

              {activePage === "students" && <>
              <header className="hod-student-management-hero">
                <div>
                  <span>STUDENT MANAGEMENT</span>
                  <h2>Manage student records</h2>
                </div>
                <span className="hod-student-management-mark" aria-hidden="true">♙</span>
              </header>

              {importPreview ? (
                <section className="hod-import-review-workspace" aria-labelledby="import-review-title">
                  <section className="hod-import-preview">
                    <header className="hod-import-preview-header">
                      <div className="hod-import-review-heading">
                        <h3 id="import-review-title">Student import review</h3>
                      </div>
                      <button
                        type="button"
                        className="hod-import-cancel-button"
                        onClick={() => {
                          setImportPreview(null);
                          setImportFile(null);
                          setImportMessage("");
                        }}
                      >
                        Start over
                      </button>
                    </header>

                    <div className="hod-import-preview-context" aria-label="Import details">
                      <div><span>Branch</span><strong>{importPreview.branch}</strong></div>
                      <div><span>Admission year</span><strong>{importPreview.admission_year}</strong></div>
                      <div><span>Academic year</span><strong>{importPreview.academic_year}</strong></div>
                      <div><span>Semester</span><strong>Semester {importPreview.semester}</strong></div>
                    </div>

                    {importPreview.valid_rows?.length > 0 && (
                      <section className="hod-import-preview-section hod-import-preview-section--valid">
                        <header className="hod-import-preview-section-header">
                          <h4>Validated students</h4>
                          <strong>{importPreview.valid_rows.length} <span>records</span></strong>
                        </header>
                        <div className="hod-import-preview-table">
                          <table>
                            <thead><tr><th scope="col">#</th><th scope="col">Student</th><th scope="col">USN</th><th scope="col">Email address</th><th scope="col">Academic details</th></tr></thead>
                            <tbody>{importPreview.valid_rows.map((student, index) => (
                              <tr key={student.row}>
                                <td><span className="hod-import-row-number">{String(index + 1).padStart(2, "0")}</span></td>
                                <td><div className="hod-import-student"><span aria-hidden="true">{student.name?.trim().charAt(0).toUpperCase() || "—"}</span><strong>{student.name}</strong></div></td>
                                <td><code>{student.usn}</code></td>
                                <td><span className="hod-import-email">{student.email}</span></td>
                                <td><div className="hod-import-academic"><span>Sem {importPreview.semester}</span><small>{importPreview.admission_year} admission · {importPreview.academic_year} academic</small></div></td>
                              </tr>
                            ))}</tbody>
                          </table>
                        </div>
                      </section>
                    )}

                    {importPreview.invalid_rows?.length > 0 && (
                      <section className="hod-import-preview-section is-invalid">
                        <header className="hod-import-preview-section-header">
                          <h4>Records to correct</h4>
                          <strong>{importPreview.invalid_rows.length} <span>records</span></strong>
                        </header>
                        <div className="hod-import-preview-table">
                          <table>
                            <thead><tr><th scope="col">Row</th><th scope="col">Student</th><th scope="col">USN</th><th scope="col">Email address</th><th scope="col">What to correct</th></tr></thead>
                            <tbody>{importPreview.invalid_rows.map((student) => (
                              <tr key={student.row}>
                                <td><span className="hod-import-row-number">{student.row}</span></td>
                                <td><div className="hod-import-student"><span aria-hidden="true">{student.name?.trim().charAt(0).toUpperCase() || "—"}</span><strong>{student.name || "Missing name"}</strong></div></td>
                                <td><code>{student.usn || "—"}</code></td>
                                <td><span className="hod-import-email">{student.email || "—"}</span></td>
                                <td><div className="hod-import-errors">{student.errors.map((error) => <span key={error}>{error}</span>)}</div></td>
                              </tr>
                            ))}</tbody>
                          </table>
                        </div>
                      </section>
                    )}
                  </section>

                  <footer className="hod-import-review-actions">
                    <button
                      type="button"
                      className="hod-primary-button"
                      disabled={importing || importPreview.valid_count === 0}
                      onClick={handleConfirmImport}
                    >
                      {importing
                        ? "Importing..."
                        : importPreview.valid_count > 0
                          ? `Confirm & Import ${importPreview.valid_count} Students`
                          : "No Valid Students to Import"}
                    </button>
                  </footer>
                </section>
              ) : (
              <div className="hod-student-management-grid">
              <section className="hod-student-panel">
                <div className="hod-panel-heading">
                  <div>
                    <h3>Bulk import</h3>
                    <p>Upload a CSV or XLSX file.</p>
                  </div>
                </div>

                <div className="hod-import-controls">
                  <label>
                    Admission Year

                    <select
                      value={importYear}
                      onChange={(event) =>
                        setImportYear(event.target.value)
                      }
                    >
                      {admissionYears.map((year) => (
                        <option key={year} value={year}>
                          {year}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label>
                    Academic Year

                    <select
                      value={importAcademicYear}
                      onChange={(event) => setImportAcademicYear(event.target.value)}
                      required
                    >
                      <option value="">Select academic year</option>
                      {admissionYears.map((year) => (
                        <option key={year} value={year}>{year}</option>
                      ))}
                    </select>
                  </label>

                  <label>
                    Semester

                    <select
                      value={importSemester}
                      onChange={(event) =>
                        setImportSemester(event.target.value)
                      }
                    >
                      <option value="">Select semester</option>

                      {semesters.map((semester) => (
                        <option key={semester} value={semester}>
                          Semester {semester}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <label className="hod-file-label">
  Excel / CSV File

  <input
    key={importFile?.name || "no-file"}
    type="file"
    accept=".csv,.xlsx"
    onChange={(event) => {
      setImportFile(event.target.files?.[0] || null);
      setImportPreview(null);
      setImportMessage("");
    }}
  />
</label>

                {importFile && (
                  <p className="hod-import-selected">
                    Selected file: {importFile.name}
                  </p>
                )}

                {importMessage && (
                  <p className="hod-student-notice" role="status">
                    {importMessage}
                  </p>
                )}
                <button
                  type="button"
                  className="hod-primary-button"
                  disabled={!importFile || !importAcademicYear || !importSemester || importing}
                  onClick={handleImport}
                >
                  {importing ? "Validating..." : "Preview & Validate"}
                </button>
                <p className="hod-import-note">
                  Review the validated student records before confirming the import.
                  Only valid records will be registered.
                </p>
              </section>

              <section className="hod-student-panel">
                <div className="hod-panel-heading">
                  <div>
                    <h3>Add a student</h3>
                    <p>Create one student record.</p>
                  </div>
                </div>

                <form
                  className="hod-student-form"
                  onSubmit={handleAddStudent}
                >
                  <div className="hod-student-form-grid">
                    <label>
                      Student Full Name

                      <input
                        type="text"
                        name="name"
                        placeholder="Enter student name"
                        value={studentForm.name}
                        onChange={updateStudentForm}
                        required
                      />
                    </label>

                    <label>
                      USN

                      <input
                        type="text"
                        name="usn"
                        placeholder="Enter USN"
                        value={studentForm.usn}
                        onChange={updateStudentForm}
                        maxLength={10}
                        style={{ textTransform: "uppercase" }}
                        pattern="[0-9][Uu][Bb][0-9]{2}[A-Za-z]{2}[0-9]{3}"
                        required
                      />
                    </label>

                    <label>
                      Email Address

                      <input
                        type="email"
                        name="email"
                        placeholder="Enter student email"
                        value={studentForm.email}
                        onChange={updateStudentForm}
                        required
                      />
                    </label>

                    <label>
                      Admission Year

                      <select
                        name="admission_year"
                        value={studentForm.admission_year}
                        onChange={updateStudentForm}
                        required
                      >
                       <option value="">Select admission year</option>

                        {admissionYears.map((year) => (
                          <option key={year} value={year}>
                            {year}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label>
                      Semester

                      <select
                        name="semester"
                        value={studentForm.semester}
                        onChange={updateStudentForm}
                        required
                      >
                      <option value="">Select semester</option>

                        {semesters.map((semester) => (
                          <option key={semester} value={semester}>
                            Semester {semester}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label>
                      Academic Year

                      <select
                        name="academic_year"
                        value={studentForm.academic_year}
                        onChange={updateStudentForm}
                        required
                      >
                        <option value="">Select academic year</option>
                        {admissionYears.map((year) => (
                          <option key={year} value={year}>{year}</option>
                        ))}
                      </select>
                    </label>
                  </div>

                  {studentError && (
                    <p className="hod-student-error" role="alert">
                      {studentError}
                    </p>
                  )}

                  
                  <button
                    type="submit"
                    className="hod-primary-button"
                    disabled={studentSubmitting}
                  >
                    {studentSubmitting ? "Registering..." : "Add Student"}
                  </button>
                </form>
                {individualAddMessage && (
  <p className="hod-student-notice" role="status">
    {individualAddMessage}
  </p>
)}
              </section>

              </div>
              )}
              </>}

              {activePage === "registered-students" && <>
              <header className="hod-registered-students-hero">
                <div>
                  <span>STUDENT DIRECTORY</span>
                  <h2>Registered students</h2>
                </div>
                <div className="hod-registered-students-total">
                  <strong>{studentPagination?.total_students ?? "—"}</strong>
                  <span>students</span>
                </div>
              </header>

              <section className="hod-student-panel hod-registered-students-panel">
                <div className="hod-directory-heading">
                  <h3>Student records</h3>
                  <span>{studentPagination?.total_students ?? 0} total</span>
                </div>

                <div className="hod-student-filters">
                  <label>
                    Admission Year

                    <select
                      value={filterYear}
                      onChange={(event) => {
                        setFilterYear(event.target.value);
                        setStudentPage(1);
                      }}
                    >
                      <option value="">All Admission Years</option>

                      {admissionYears.map((year) => (
                        <option key={year} value={year}>
                          {year}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label>
                    Academic Year

                    <select
                      value={filterAcademicYear}
                      onChange={(event) => {
                        setFilterAcademicYear(event.target.value);
                        setStudentPage(1);
                      }}
                    >
                      <option value="">All Academic Years</option>
                      {admissionYears.map((year) => (
                        <option key={year} value={year}>{year}</option>
                      ))}
                      <option value="null">Not specified</option>
                    </select>
                  </label>

                  <label>
                    Semester

                    <select
                      value={filterSemester}
                      onChange={(event) => {
                        setFilterSemester(event.target.value);
                        setStudentPage(1);
                      }}
                    >
                      <option value="">All Semesters</option>

                      {semesters.map((semester) => (
                        <option key={semester} value={semester}>
                          Semester {semester}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="hod-search-field">
                    Search USN / Name / Email

                    <input
                      type="search"
                      placeholder="Enter USN, name or email"
                      value={studentSearch}
                      onChange={(event) => {
                        setStudentSearch(event.target.value);
                        setStudentPage(1);
                      }}
                    />
                  </label>
                </div>

                <div className="hod-student-toolbar">
                  <span>
                    {studentPagination?.total_students ?? visibleStudents.length} matching student(s)
                  </span>

                 
                </div>

                {selectedStudents.length > 0 && (
                  <div className="hod-bulk-toolbar">
                    <span>
                      {selectedStudents.length} student(s) selected
                    </span>

                    <div>
                      <button
                        type="button"
                        className="hod-activate-button"
                        disabled={studentActionBusy}
                        onClick={() => handleBulkStatusChange(true)}
                      >
                        {studentActionBusy ? "Updating…" : "Activate selected"}
                      </button>

                      <button
                        type="button"
                        className="hod-deactivate-button"
                        disabled={studentActionBusy}
                        onClick={() => handleBulkStatusChange(false)}
                      >
                        {studentActionBusy ? "Updating…" : "Deactivate selected"}
                      </button>

                      {selectedUnactivatedStudentIds.length > 0 && <button
                        type="button"
                        className="hod-resend-activation-button"
                        disabled={studentActionBusy}
                        onClick={() => handleResendActivation(selectedUnactivatedStudentIds)}
                      >
                        Resend activation links
                      </button>}
                    </div>
                  </div>
                )}

                {studentListError && (
                  <p className="hod-student-error" role="alert">
                    {studentListError}
                  </p>
                )}

                {studentLoading ? (
                  <div className="hod-student-empty">
                    Loading registered students...
                  </div>
                ) : visibleStudents.length === 0 ? (
                  <div className="hod-student-empty">
                    No students match the selected filters.
                  </div>
                ) : (
                  <div className="hod-student-table-wrapper">
                    <table className="hod-student-table">
                      <thead>
                        <tr>
                          <th>
                            <input
                              type="checkbox"
                              aria-label="Select all visible students"
                              checked={allVisibleSelected}
                              onChange={toggleAllVisible}
                            />
                          </th>

                          <th>Name</th>
                          <th>USN</th>
                          <th>Email</th>
                          <th>Semester</th>
                          <th>Admission Year</th>
                          <th>Academic Year</th>
                          <th>Status</th>
                          <th>Actions</th>
                        </tr>
                      </thead>

                      <tbody>
                        {visibleStudents.map((student) => (
                          <tr key={student.id}>
                            <td>
                              <input
                                type="checkbox"
                                aria-label={`Select ${student.name}`}
                                checked={selectedStudents.includes(
                                  student.id
                                )}
                                onChange={() =>
                                  toggleStudentSelection(student.id)
                                }
                              />
                            </td>

                            <td>{student.name}</td>
                            <td>{student.usn}</td>
                            <td>{student.email}</td>
                            <td>{student.semester}</td>
                            <td>{student.admission_year || "—"}</td>
                            <td>{student.academic_year || "—"}</td>

                            <td>
                              <span
                                className={
                                  student.is_active
                                    ? "hod-status-active"
                                    : "hod-status-inactive"
                                }
                              >
                                {student.is_active ? "Active" : "Inactive"}
                              </span>
                            </td>

                            <td>
                              <div className="hod-student-actions">
                              <button
                                type="button"
                                disabled={studentActionBusy}
                                className={
                                  student.is_active
                                    ? "hod-deactivate-button"
                                    : "hod-activate-button"
                                }
                                onClick={() =>
                                  handleSingleStatusChange(
                                    student,
                                    !student.is_active
                                  )
                                }
                              >
                                {student.is_active
                                  ? "Deactivate"
                                  : "Activate"}
                              </button>

                              {student.is_active && !student.is_activated && (
                                <button
                                  type="button"
                                  className="hod-resend-activation-button"
                                  disabled={studentActionBusy}
                                  onClick={() => handleResendActivation([student.id])}
                                >
                                  {student.activation_email_status === "FAILED"
                                    ? "Retry invitation"
                                    : "Resend invitation"}
                                </button>
                              )}
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {studentPagination && studentPagination.total_pages > 1 && (
                  <div className="hod-student-toolbar" aria-label="Student pagination">
                    <button
                      type="button"
                      onClick={() => changeStudentPage(studentPage - 1)}
                      disabled={studentPage <= 1}
                    >
                      Previous
                    </button>
                    <span>
                      Page {studentPagination.page} of {studentPagination.total_pages}
                    </span>
                    <button
                      type="button"
                      onClick={() => changeStudentPage(studentPage + 1)}
                      disabled={studentPage >= studentPagination.total_pages}
                    >
                      Next
                    </button>
                  </div>
                )}

                {studentMessage && (
                  <p className="hod-student-notice" role="status">
                    {studentMessage}
                  </p>
                )}
              </section>
              </>}
            </section>
          )}

{/* OTHER MODULES */}
{electionError && <p className="hod-student-error" role="alert">{electionError}</p>}
{electionMessage && <p className="hod-student-notice" role="status">{electionMessage}</p>}

{activePage === "elections" && (
  <section className="hod-election-module">
    <header className="hod-election-hero">
        <div><span>DEPARTMENT ELECTIONS</span><h2>Branch elections</h2><p>Create, review, and conduct elections.</p></div>
      <div aria-hidden="true">▣</div>
    </header>
    <div className="hod-election-workspace">
      <aside className="hod-election-create-panel">
        <div className="hod-candidate-panel-heading"><span>01</span><div><h3>Create an election</h3></div></div>
        <form className="hod-election-form" onSubmit={handleCreateElection}>
          <label>Election title<input value={electionForm.title} onChange={(event) => setElectionForm((previous) => ({ ...previous, title: event.target.value }))} maxLength="200" placeholder="e.g. CSE CR Election" required /></label>
          <label>Description <small>Optional</small><textarea value={electionForm.description} onChange={(event) => setElectionForm((previous) => ({ ...previous, description: event.target.value }))} maxLength="5000" rows="3" placeholder="Brief election context" /></label>
          <div className="hod-election-form-grid">
            <label>Election type<select value={electionForm.election_type} onChange={(event) => setElectionForm((previous) => ({ ...previous, election_type: event.target.value }))}><option value="CR">Class Representative</option><option value="FR">Faculty Representative</option><option value="CUSTOM">Custom branch election</option></select></label>
            <label>Admission year<select value={electionForm.admission_year} onChange={(event) => setElectionForm((previous) => ({ ...previous, admission_year: event.target.value }))} required><option value="">Select year</option>{admissionYears.map((year) => <option key={year} value={year}>{year}</option>)}</select></label><label>Academic year<select value={electionForm.academic_year} onChange={(event) => setElectionForm((previous) => ({ ...previous, academic_year: event.target.value }))} required><option value="">Select year</option>{admissionYears.map((year) => <option key={year} value={year}>{year}</option>)}</select></label><label>Semester<select value={electionForm.semester} onChange={(event) => setElectionForm((previous) => ({ ...previous, semester: event.target.value }))} required><option value="">Select semester</option>{semesters.map((semester) => <option key={semester} value={semester}>Semester {semester}</option>)}</select></label>
            <label>Voting minutes<input type="number" min="1" max="10080" value={electionForm.duration_minutes} onChange={(event) => setElectionForm((previous) => ({ ...previous, duration_minutes: event.target.value }))} required /></label>
          </div>
          {electionAvailabilityChecking && electionAvailabilityNotice && <p className="hod-election-annual-notice" role="status">{electionAvailabilityNotice}</p>}
          {annualElectionUnavailable && !electionAvailabilityChecking && electionAvailabilityNotice && <p className="hod-election-annual-notice" role="alert">{electionAvailabilityNotice}</p>}
          <button type="submit" disabled={Boolean(electionActionKey) || electionAvailabilityChecking || annualElectionUnavailable}>{electionActionKey === "create" ? "Creating…" : "Create draft"} <span aria-hidden="true">→</span></button>
        </form>
      </aside>
      <section className="hod-election-list-panel">
        <div className="hod-candidate-list-heading"><div><span className="hod-candidate-eyebrow">02 · ELECTION DIRECTORY</span><h3>Department elections</h3><p>Each card shows the live workflow state and approved candidate readiness.</p></div><strong className="hod-election-total">{elections.length} election{elections.length === 1 ? "" : "s"}</strong></div>
        {electionsLoading ? <div className="hod-election-empty"><span>◌</span><h4>Loading elections</h4></div> : elections.length === 0 ? <div className="hod-election-empty"><span>▣</span><h4>No elections created</h4></div> : <div className="hod-election-card-grid">{elections.map((election) => <article className="hod-election-card" key={election.id}>
          <div className="hod-election-card-top"><span className="hod-election-type">{election.election_type}</span><span className={`hod-election-status ${election.status.toLowerCase()}`}>{election.status}</span></div>
          <h4>{election.title}</h4>
          <p className="hod-election-cohort">{election.admission_year && election.academic_year && election.semester ? `Admission ${election.admission_year} · Academic ${election.academic_year} · Semester ${election.semester}` : "Branch-wide electorate · All active students"}</p>
          {election.description && <p className="hod-election-description">{election.description}</p>}
          <dl className="hod-election-dates"><div><dt>{election.status === "CLOSED" ? "Opened" : "Opens"}</dt><dd>{formatElectionDate(election.opens_at)}</dd></div><div><dt>{election.status === "CLOSED" ? "Closed" : "Closes"}</dt><dd>{formatElectionDate(election.closes_at)}</dd></div></dl>
          <div className="hod-election-metrics"><div><strong>{election.eligible_voters}</strong><span>eligible voters</span></div><div><strong>{election.approved_candidates}</strong><span>approved candidates</span></div><div><strong>{election.duration_minutes}</strong><span>minutes</span></div></div>
          <div className="hod-election-actions">{election.status === "DRAFT" && <><button type="button" className="edit" disabled={Boolean(electionActionKey)} onClick={() => handleEditElection(election)}>Edit</button><button type="button" className="start" disabled={Boolean(electionActionKey)} onClick={() => changeElectionStatus(election.id, "start")}>{electionActionKey === `election-${election.id}-start` ? "Starting…" : "Start voting"}</button></>}{election.status === "OPEN" && <button type="button" className="close" disabled={Boolean(electionActionKey)} onClick={() => changeElectionStatus(election.id, "close")}>{electionActionKey === `election-${election.id}-close` ? "Closing…" : "Close voting"}</button>}{election.status === "CLOSED" && <button type="button" className="results" onClick={() => { setActivePage("results"); loadResult(election.id); }}>View final results</button>}</div>
        </article>)}</div>}
      </section>
    </div>
  </section>
)}

{activePage === "candidates" && (
  <section className="hod-candidate-module">
    <header className="hod-candidate-hero">
      <div>
        <span className="hod-candidate-eyebrow">ELECTION CONTROL</span>
        <h2>Candidate management</h2>
        <p>Register, assign a unique election symbol, and review each candidate before voting opens.</p>
      </div>
      <div className="hod-candidate-hero-mark" aria-hidden="true">★</div>
    </header>

    <div className="hod-candidate-workspace">
      <aside className="hod-candidate-form-panel">
        <div className="hod-candidate-panel-heading">
          <span>01</span>
          <div><h3>Register a candidate</h3><p>Select a draft election first.</p></div>
        </div>

        <label className="hod-candidate-label">
          Election
          <select value={selectedElectionId} onChange={(event) => { setSelectedElectionId(event.target.value); loadCandidates(event.target.value); }}>
            <option value="">Select a draft election</option>
            {elections.filter((election) => ["DRAFT", "SCHEDULED"].includes(election.status)).map((election) => <option key={election.id} value={election.id}>{election.title} · Semester {election.semester}</option>)}
          </select>
        </label>

        <form className="hod-candidate-form" onSubmit={handleCandidateSubmit}>
          <label className="hod-candidate-label">
            Student USN
            <input value={candidateUsn} onChange={(event) => setCandidateUsn(event.target.value.toUpperCase())} placeholder="4UB23CS026" maxLength="10" required />
          </label>

          <fieldset className="hod-symbol-picker" disabled={!selectedElectionId || !candidateSymbols.length}>
            <legend>Election symbol <small>Unique within this election</small></legend>
            <div className="hod-symbol-grid">
              {candidateSymbols.map((symbol) => <button key={symbol.key} type="button" className={candidateSymbolKey === symbol.key ? "selected" : ""} onClick={() => setCandidateSymbolKey(symbol.key)} aria-label={symbol.label} aria-pressed={candidateSymbolKey === symbol.key} title={symbol.label}><span>{symbol.glyph}</span></button>)}
            </div>
            {!candidateSymbols.length && <p>Loading approved symbols…</p>}
          </fieldset>

          <label className="hod-candidate-label">
            Manifesto <span>Optional</span>
            <textarea value={candidateManifesto} onChange={(event) => setCandidateManifesto(event.target.value)} maxLength="5000" rows="4" placeholder="Brief candidate statement" />
          </label>
          <button className="hod-candidate-submit" type="submit" disabled={!selectedElectionId || !candidateSymbols.length || Boolean(electionActionKey)}>{electionActionKey === "candidate-create" ? "Registering…" : "Register candidate"} <span aria-hidden="true">→</span></button>
        </form>
      </aside>

      <section className="hod-candidate-list-panel" aria-live="polite">
        <div className="hod-candidate-list-heading">
          <div>
            <span className="hod-candidate-eyebrow">02 · REVIEW QUEUE</span>
            <h3>{selectedElectionId ? "Registered candidates" : "Choose an election"}</h3>
            <p>{selectedElectionId ? "Approve only eligible students. Symbols cannot change once voting opens." : "Candidate records appear here after an election is selected."}</p>
          </div>
          {selectedElectionId && <div className="hod-candidate-counts"><span>{candidates.length} total</span><strong>{candidates.filter((candidate) => candidate.review_status === "APPROVED").length} approved</strong></div>}
        </div>

        {!selectedElectionId ? <div className="hod-candidate-empty"><span aria-hidden="true">⌁</span><h4>No election selected</h4><p>Select a draft election to view its candidate queue.</p></div> : candidates.length === 0 ? <div className="hod-candidate-empty"><span aria-hidden="true">♧</span><h4>No candidates yet</h4><p>Register the first eligible candidate using the panel on the left.</p></div> : <div className="hod-candidate-card-grid">{candidates.map((candidate) => {
          const reviewStatus = candidate.review_status || (candidate.is_approved ? "APPROVED" : "PENDING");
          return <article className="hod-candidate-card" key={candidate.id}>
            <div className="hod-candidate-card-top">
              <div className="hod-candidate-symbol" title={candidate.symbol?.label || "Symbol pending"}>{candidate.symbol?.glyph || "◌"}</div>
              <span className={`hod-candidate-status ${reviewStatus.toLowerCase()}`}>{reviewStatus}</span>
            </div>
            <h4>{candidate.name}</h4>
            <p className="hod-candidate-usn">USN · {candidate.usn}</p>
            <p className="hod-candidate-manifesto">{candidate.manifesto || "No manifesto submitted."}</p>
            {reviewStatus === "PENDING" || !candidate.is_approved ? <div className="hod-candidate-actions"><button type="button" className="approve" disabled={Boolean(electionActionKey)} onClick={() => reviewCandidate(candidate.id, "approve")}>{electionActionKey === `candidate-${candidate.id}` ? "Saving…" : "Approve"}</button><button type="button" className="reject" disabled={Boolean(electionActionKey)} onClick={() => reviewCandidate(candidate.id, "reject")}>Reject</button></div> : <div className="hod-candidate-reviewed">Reviewed and locked for this draft</div>}
          </article>;
        })}</div>}
      </section>
    </div>
  </section>
)}

{activePage === "results" && (
  <section className="hod-results-module" aria-labelledby="hod-results-heading">
    <header className="hod-results-hero">
      <div><span>FINAL RESULTS</span><h2 id="hod-results-heading">Election results</h2><p>Review closed ballot outcomes and aggregate turnout. Individual ballot choices remain private.</p></div>
      <div className="hod-results-hero-mark" aria-hidden="true">▥</div>
    </header>
    <section className="hod-results-picker" aria-label="Closed elections">
      <div className="hod-results-picker__heading"><div><h3>Closed elections</h3><p>Select an election to view its final count.</p></div><span>{electionGroups.closed.length} available</span></div>
      {electionsLoading ? <div className="hod-results-empty"><span aria-hidden="true">◌</span><p>Loading closed elections…</p></div> : electionGroups.closed.length === 0 ? <div className="hod-results-empty"><span aria-hidden="true">▥</span><h4>No final results yet</h4><p>Results become available here after an election is closed.</p></div> : <div className="hod-results-picker__list">{electionGroups.closed.map((election) => <button key={election.id} type="button" className={result?.election?.id === election.id ? "is-selected" : ""} onClick={() => loadResult(election.id)}><span className="hod-results-picker__type">{election.election_type}</span><strong>{election.title}</strong><small>{election.status === "CLOSED" ? "Closed" : "Voting ended"} {formatElectionDate(election.closes_at)}</small><span className="hod-results-picker__view">View result →</span></button>)}</div>}
    </section>
    {resultLoading && <div className="hod-results-empty" aria-live="polite"><span aria-hidden="true">◌</span><p>Calculating final results…</p></div>}
    {result && (() => {
const totalVotes = Number(result.ballot_count) || 0;
const noVotesRecorded = totalVotes === 0;
      const winnerIds = new Set((result.winners || []).map((candidate) => candidate.id));
      return <section className="hod-final-result" aria-live="polite">
        <header className="hod-final-result__header">
<div><div className="hod-final-result__labels"><span>{result.election.election_type || "Election"}</span><span className="hod-final-result__status">Final · closed</span></div><h3>{result.election.title}</h3><p>{result.election.description || "Final vote totals for this completed election."}</p><small>{result.election.branch || "UBDTCE"}{result.election.semester ? ` · Semester ${result.election.semester}` : ""} · Closed {formatElectionDate(result.election.closes_at)}</small></div>
<div className={`hod-final-result__outcome ${result.is_tie ? "is-tie" : ""}`}><span aria-hidden="true">{result.is_tie ? "=" : "★"}</span><div><strong>{noVotesRecorded ? "No votes recorded" : result.is_tie ? "Tie result" : result.winners?.length ? "Winner declared" : "No winner"}</strong><small>{noVotesRecorded ? "No valid ballots were recorded for this election." : result.is_tie ? "Top candidates received the same vote count." : result.winners?.length ? result.winners[0].name : "No eligible candidate total is available."}</small></div></div>
        </header>
        <div className="hod-result-summary">
          <article><span>Turnout</span><strong>{result.turnout_percentage}%</strong><small>{result.participation_count} of {result.eligible_voters} eligible voters</small></article>
<article><span>Total valid votes</span><strong>{result.ballot_count}</strong><small>Final ballot total</small></article>
          <article className={result.integrity_check ? "is-verified" : "is-attention"}><span>Count verification</span><strong>{result.integrity_check ? "Verified" : "Review required"}</strong><small>{result.integrity_check ? "Participation and ballot totals match" : "Participation and ballot totals differ"}</small></article>
        </div>
        {result.candidates.length === 0 ? <div className="hod-results-empty"><span aria-hidden="true">◌</span><h4>No approved candidates</h4><p>This closed election has no approved candidate records to display.</p></div> : <div className="hod-result-candidate-list">{result.candidates.map((candidate, index) => {
const voteShare = Number.isFinite(Number(candidate.vote_percentage))
  ? Number(candidate.vote_percentage)
  : totalVotes ? Math.round((Number(candidate.vote_count || 0) / totalVotes) * 10000) / 100 : 0;
          const isWinner = winnerIds.has(candidate.id);
          const imageUrl = candidate.photo_url || candidate.photo || candidate.image_url;
          return <article className={`hod-result-candidate ${isWinner ? "is-winner" : ""}`} key={candidate.id}>
            <span className="hod-result-rank">{index + 1}</span>
            <div className="hod-result-candidate__photo">{imageUrl ? <img src={imageUrl} alt="" /> : <span>{candidateInitials(candidate)}</span>}</div>
            <div className="hod-result-candidate__main"><div className="hod-result-candidate__name"><div><h4>{candidate.name}</h4><p>USN · {candidate.usn}</p></div>{isWinner && <span className="hod-result-winner-badge">{result.is_tie ? "Tied lead" : "Winner"}</span>}</div><div className="hod-result-candidate__bar" aria-label={`${candidate.name}: ${voteShare}%`}><span style={{ width: `${voteShare}%` }} /></div><div className="hod-result-candidate__meta"><span className="hod-result-candidate__symbol" aria-label={`Election symbol: ${candidate.symbol?.label || "unassigned"}`} title={candidate.symbol?.label || "Election symbol"}>{candidate.symbol?.glyph || "◌"}</span>{candidate.manifesto && <span>{candidate.manifesto}</span>}</div></div>
            <div className="hod-result-votes"><strong>{candidate.vote_count}</strong><span>vote{candidate.vote_count === 1 ? "" : "s"}</span><small>{voteShare}%</small></div>
          </article>;
        })}</div>}
      </section>;
    })()}
  </section>
)}
          <footer className="hod-footer">
            <span>UBDTCE Secure E-Voting System</span>
            <span>HOD Portal</span>
          </footer>
        </div>
      </main>
    </div>
  );
}
