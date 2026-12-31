"""Single-job qstat replies, independent of scheduling and locking."""

import subprocess
import unittest
from unittest.mock import Mock

from pbs_qstat import JobState, classify_job, listed_jobs, query_job


class QstatReplyTests(unittest.TestCase):
    missing = "qstat: Unknown Job Id 42.test"

    def test_torque_expired_history_requires_exact_diagnostic(self):
        job = "42.test"
        msg = f"qstat: Unknown Job Id Error {job}\n"
        for unfolded, rc, out, err, expected in (
            (True, 153, "", msg, JobState.MISSING),
            (True, 153, "", msg.rstrip(), JobState.MISSING),
            (False, 153, "", msg, JobState.UNKNOWN),
            (True, 1, "", msg, JobState.UNKNOWN),
            (True, 0, "", msg, JobState.UNKNOWN),
            (True, -9, "", msg, JobState.UNKNOWN),
            (True, 153, msg, "", JobState.UNKNOWN),
            (True, 153, "Unauthorized", msg, JobState.UNKNOWN),
            (True, 153, "job_state = R", msg, JobState.UNKNOWN),
            (True, 153, "", msg + "qstat: cannot connect", JobState.UNKNOWN),
            (True, 153, "", msg + msg, JobState.UNKNOWN),
            (True, 153, "", msg.replace(job, "42"), JobState.UNKNOWN),
            (True, 153, "", msg.replace(job, "42.other"), JobState.UNKNOWN),
            (True, 153, "", msg.replace(job, "420.test"), JobState.UNKNOWN),
        ):
            with self.subTest(unfolded=unfolded, rc=rc, out=out, err=err):
                result = subprocess.CompletedProcess([], rc, out, err)
                run = Mock(return_value=result)
                self.assertEqual(query_job(job, run=run, unfolded=unfolded), (expected, result))
                args = ["qstat", "-f", "-1", job] if unfolded else ["qstat", "-f", job]
                run.assert_called_once_with(args, capture_output=True, text=True, timeout=15)

    def test_torque_label_requires_the_full_table_and_matching_server(self):
        header = ("\nlab: \n   Req'd    Req'd    Elap\n"
                  "Job ID  Username Queue Jobname SessID NDS TSK Memory Time S Time\n"
                  "------ ----- ----\n")
        row = "42.lab operator workers demo 222 1 4 -- 00:20 R 00:00\n"
        self.assertEqual(listed_jobs(0, header + row, ""), {"42.lab"})
        for out in ("lab:\n", "ERR:\n" + row, "qstat:" + header,
                    header + "cannot connect\n", header + row.replace("42.lab", "42.other"),
                    header.replace("lab:", "qstat:") + row):
            self.assertIsNone(listed_jobs(0, out, ""))
        self.assertIsNone(listed_jobs(0, header + row, "cannot connect"))

    def test_failed_pipe_decode_and_diagnostic_assignments(self):
        out = "    job_state = F\n"
        for stdout, stderr in ((None, ""), ("", None), (b"", "")):
            self.assertIsNone(listed_jobs(0, stdout, stderr))
        for rc, stdout, stderr in ((0, out, None), (1, None, self.missing),
                                   (0, out + "    error=13", ""), (0, out + "    TIMEOUT=1", "")):
            self.assertIs(classify_job("42.test", rc, stdout, stderr), JobState.UNKNOWN)

    def test_conflicting_states_after_an_attribute(self):
        for indent in ("\t", "    "):
            out = ("Job Id: 42.test\n    Job_Name = demo\n"
                   f"{indent}job_state = R\n    job_state = F\n")
            with self.subTest(indent=indent):
                self.assertIs(classify_job("42.test", 0, out, ""), JobState.UNKNOWN)

    def test_tab_cannot_hide_a_header_state_or_diagnostic(self):
        finished = "    job_state = F\n"
        for attribute in ("Job_Name = demo", "Variable_List = PADDING=" + "x" * 40 + ","):
            for extra in ("Job Id: 78.other", "job_state=R", "job_state = F",
                          "Access denied by server", "Unable to connect to server",
                          "Unauthorized", "Unexpected error (code=1)"):
                wrapped = f"    {attribute}\n\t{extra}\n"
                for fields in (wrapped + finished, finished + wrapped):
                    with self.subTest(fields=fields):
                        out = "Job Id: 42.test\n" + fields
                        self.assertIs(classify_job("42.test", 0, out, ""), JobState.UNKNOWN)

    def test_header_must_precede_all_attributes(self):
        header = "Job Id: 42.test\r\n"
        name = "    Job_Name = demo\r\n"
        finished = "    job_state = F\r\n"
        for out in (finished + header + name, name + header + finished,
                    name + "\r\n" + header + finished, header + name + header + finished):
            with self.subTest(out=out):
                self.assertIs(classify_job("42.test", 0, out, ""), JobState.UNKNOWN)
        for prefix in ("", "\r\n" + header, header + name):
            with self.subTest(prefix=prefix):
                self.assertIs(classify_job("42.test", 0, prefix + finished, ""), JobState.TERMINAL)

    def test_compact_diagnostics_cannot_extend_a_short_attribute(self):
        finished = "    job_state = F\n"
        for indent in ("\t", "        "):
            for message in ("EACCES", "ECONNREFUSED", "Timeout", "连接失败", "error=1"):
                extra = f"    Job_Name = demo\n{indent}{message}\n"
                for out in (finished + extra, extra + finished):
                    with self.subTest(out=out):
                        self.assertIs(classify_job("42.test", 0, out, ""), JobState.UNKNOWN)

    def test_a_wrap_point_alone_does_not_confirm_a_value(self):
        for previous in ("    Variable_List = X=1,\n\tPATH=/bin:/usr/bin",
                         "    Output_Path = host:/" + "d" * 55):
            for extra in ("EACCES", "ETIMEDOUT", "qstat:failure", "job_state=R",
                          "Timeout", "权限不足", "连接失败", "error=13"):
                with self.subTest(previous=previous, extra=extra):
                    out = f"    job_state = F\n{previous}\n\t{extra}\n"
                    self.assertIs(classify_job("42.test", 0, out, ""), JobState.UNKNOWN)

    def test_wrapped_paths_and_variable_assignments_remain_data(self):
        for value in ("    Variable_List = X=1,\n\tEACCES=0",
                      "    Variable_List = X=1,\n\tTIMEOUT=13,LABEL=连接失败",
                      "    Variable_List = PATH=/home/worker/" + "x" * 41 + "\n\t/bin:/usr/bin",
                      "    Error_Path = host:/" + "d" * 56 + "\n\terror.log",
                      "    Output_Path = host:/" + "d" * 55 + "\n\toutput.log"):
            with self.subTest(value=value):
                out = f"Job Id: 42.test\n{value}\n    job_state = F\n"
                self.assertIs(classify_job("42.test", 0, out, ""), JobState.TERMINAL)

    def test_a_nested_assignment_is_not_a_state_field(self):
        variables = "    Variable_List = PADDING=" + "x" * 40 + ",\n"
        for indent in ("\t", "        ", "            ", " \t", "\t ", "  ", "    ", ""):
            with self.subTest(indent=indent):
                out = variables + indent + "job_state=F\n"
                self.assertIs(classify_job("42.test", 0, out, ""), JobState.UNKNOWN)
        for out in ("        job_state = F\n", "    JOB_STATE = R\n    job_state = F\n",
                    "    variable_list = TEST=1,\n    job_state=F\n",
                    "    job_state = F\n" + variables):
            with self.subTest(out=out):
                self.assertIs(classify_job("42.test", 0, out, ""), JobState.UNKNOWN)

    def test_variable_names_are_not_permission_errors(self):
        variables = "    Variable_List = PADDING=" + "x" * 40 + ",\n"
        for indent in ("\t", "        "):
            for name in ("AUTHORIZED_USER", "UNAUTHORIZED_USER"):
                wrapped = f"{variables}{indent}{name}=0,PATH=/bin:/usr/bin\n"
                for state, expected in (("F", JobState.TERMINAL), ("R", JobState.ACTIVE)):
                    field = f"    job_state = {state}\n"
                    for out in (wrapped + field, field + wrapped):
                        with self.subTest(out=out):
                            self.assertIs(classify_job("42.test", 0, out, ""), expected)

    def test_only_a_variable_assignment_can_follow_a_list_separator(self):
        prefix = "    job_state = F\n    Variable_List = X=1,\n"
        for extra in ("Unauthorized", "Unauthorized user=0", "UNAUTHORIZED_USER",
                      "Access denied (code=1)", "qstat: error=1", "job_state=R"):
            with self.subTest(extra=extra):
                self.assertIs(classify_job("42.test", 0, prefix + "\t" + extra, ""), JobState.UNKNOWN)

    def test_only_a_standalone_missing_job_diagnostic_clears_a_failed_query(self):
        for message in (self.missing, "Invalid Job Id 42.test", "QSTAT: unknown job id 42.test"):
            for out, err in ((message, ""), ("", f"\n{message}\r\n")):
                with self.subTest(stdout=out, stderr=err):
                    self.assertIs(classify_job("42.test", 1, out, err), JobState.MISSING)

    def test_missing_diagnostic_requires_a_matching_qualified_id(self):
        for message in ("Unknown Job", "Invalid Job", "Invalid Job Id", "QSTAT: unknown job id"):
            for out, err in ((message, ""), ("", message)):
                with self.subTest(out=out, err=err):
                    self.assertIs(classify_job("42.test", 1, out, err), JobState.UNKNOWN)
        for job in ("42", "bad-id", "-f", "", "42.", "42.test\n", None, 42):
            with self.subTest(job=job):
                self.assertIs(classify_job(job, 1, "", f"Unknown Job Id {job}"), JobState.UNKNOWN)
                self.assertIs(classify_job(job, 0, "job_state = F", ""), JobState.UNKNOWN)

    def test_listings_must_be_recognizable_and_free_of_errors(self):
        self.assertEqual(listed_jobs(0, "", ""), set())
        for listing in (
            "Job id Name User Time Use S Queue\n----------\n42.test job me 00:00 R workq",
            "Server: host\nReq'd Req'd Elap\nJob ID Username Queue Jobname SessID NDS TSK Memory Time S Time\n"
            "------- --- -----\n42.test me workq job 1 1 2 4gb 10:00 Q --",
        ):
            with self.subTest(listing=listing):
                self.assertEqual(listed_jobs(0, listing, ""), {"42.test"})
                self.assertIsNone(listed_jobs(0, listing, "denied"))
                self.assertIsNone(listed_jobs(0, listing + "\nqstat: cannot connect", ""))
                self.assertIsNone(listed_jobs(1, listing, ""))

    def test_conflicting_diagnostics_in_either_stream(self):
        for problem in ("qstat: cannot connect to server", "Connection refused",
                        "Unauthorized", "permission denied", "unexpected diagnostic"):
            for first, second in ((problem, self.missing), (self.missing, problem)):
                both = f"{first}\n{second}"
                for out, err in ((first, second), (both, ""), ("", both), ("", f"{first} - {second}")):
                    with self.subTest(stdout=out, stderr=err):
                        self.assertIs(classify_job("42.test", 1, out, err), JobState.UNKNOWN)

    def test_inconclusive_replies(self):
        finished = "    job_state = F\n"
        for rc, out, err in (
            (1, "", "cannot connect"), (1, "", "Unauthorized"),
            (1, "", "Unknown Job Id 420.test"), (1, "Unknown Job Id 42Xtest", ""),
            (1, "Job Id 42.test", "qstat: Unknown "), (1, "qstat: Unknown ", "Job Id 42.test"),
            (-9, "", self.missing), (0, self.missing, ""), (0, "", ""),
            (1, finished, ""), (1, finished, "cannot connect"),
            (0, finished, "qstat: Unauthorized"), (0, finished + "cannot connect", ""),
            (0, finished + "\tqstat: cannot connect", ""), (0, finished + "\tUnauthorized", ""),
            (0, finished + "\tpbs_iff: cannot connect to server", ""),
            (0, "Variable_List = X=1,\n\tjob_state=F", ""),
            (0, finished + "Variable_List = X=1,\n\tpbs_iff: cannot connect", ""),
            (0, "Job Id: 42.test\nJob Id: 42.test\n" + finished, ""),
            (0, finished + self.missing, ""), (0, "", finished),
            (0, finished + "job_state = R", ""), (0, finished * 2, ""),
            (0, "Job Id: 420.test\n" + finished, ""), (0, "job_state = F?", ""),
        ):
            with self.subTest(returncode=rc, stdout=out, stderr=err):
                self.assertIs(classify_job("42.test", rc, out, err), JobState.UNKNOWN)

    def test_only_the_actual_state_field_counts(self):
        for state in ("R", "Q", "C", "F"):
            expected = JobState.TERMINAL if state in ("C", "F") else JobState.ACTIVE
            out = ("Job Id: 42.test\n    Job_Name = job_state = F\n"
                   "    Variable_List = TITLE=Unknown Job,\n\tLABEL=Unknown Job,\n\tPATH=/bin:/usr/bin\n\tmore\n"
                   f"    job_state = {state}\n    resources_used.cput = 01:23:45\n")
            with self.subTest(state=state):
                self.assertIs(classify_job("42.test", 0, out, ""), expected)
