#!/usr/bin/python

import json
import os
import subprocess

from ansible.module_utils.basic import AnsibleModule


DOCUMENTATION = r"""
module: picodata_sql
short_description: Execute SQL through a Picodata admin socket
description:
  - Executes SQL using C(picodata admin --json) without a shell.
  - Returns SELECT rows as native Ansible values and DDL/DML affected-row counts.
  - A standalone EXPLAIN statement is returned as text.
version_added: "26.2.3"
requirements:
  - Picodata 26.1 or newer on the managed host.
options:
  sql:
    description:
      - SQL statement or script to execute.
      - The value is marked C(no_log) because SQL can contain credentials.
    type: str
    required: true
    no_log: true
  socket:
    description:
      - Path to the Picodata instance admin Unix socket.
    type: path
    required: true
  picodata_bin:
    description:
      - Path to the Picodata executable.
      - The accompanying action plugin sets this to C({{ bin_dir }}/picodata).
      - If C(bin_dir) is undefined, C(/usr/bin/picodata) is used.
    type: path
    default: "{{ bin_dir }}/picodata"
  timeout:
    description:
      - SQL execution timeout in seconds.
    type: int
    default: 60
notes:
  - The admin socket bypasses regular database authentication and provides administrative privileges.
  - Only standalone EXPLAIN statements are supported as text results. Do not combine EXPLAIN with other statements.
author:
  - Picodata
"""

EXAMPLES = r"""
- name: Read cluster instances
  picodata_sql:
    socket: /var/run/picodata/demo/default-1000.sock
    sql: SELECT name, picodata_version FROM _pico_instance;
  register: instances

- name: Show instance names
  ansible.builtin.debug:
    msg: "{{ instances.rows | map(attribute='name') | list }}"

- name: Execute several statements
  picodata_sql:
    socket: /var/run/picodata/demo/default-1000.sock
    sql: |
      CREATE TABLE example (id INTEGER NOT NULL, PRIMARY KEY (id));
      INSERT INTO example VALUES (1);
    timeout: 120
  register: script_result
"""

RETURN = r"""
changed:
  description: Whether at least one statement returned an affected-row count.
  type: bool
  returned: always
result_count:
  description: Number of statement results returned by Picodata.
  type: int
  returned: always
results:
  description:
    - Results in statement order.
    - A rows result contains rows and row_count.
    - An affected result contains row_count.
    - A standalone EXPLAIN statement produces a text result.
  type: list
  elements: dict
  returned: always
rows:
  description: Selected rows. Present only for a single rows result.
  type: list
  elements: dict
  returned: when applicable
row_count:
  description: Selected or affected row count. Present for a single rows or affected result.
  type: int
  returned: when applicable
text:
  description: Query plan. Present only for a standalone text result.
  type: str
  returned: when applicable
"""


class ResultParseError(Exception):
    pass


def parse_results(stdout):
    decoder = json.JSONDecoder()
    results = []
    position = 0

    while True:
        while position < len(stdout) and stdout[position].isspace():
            position += 1
        if position == len(stdout):
            break

        try:
            value, end = decoder.raw_decode(stdout, position)
        except ValueError as exc:
            if not results and stdout.strip():
                return [{"index": 0, "kind": "text", "text": stdout.rstrip()}]
            raise ResultParseError(
                "Picodata returned non-JSON output after result {0}. "
                "EXPLAIN must be executed as a standalone statement: {1}".format(
                    len(results), exc
                )
            ) from exc

        result = {"index": len(results)}
        if isinstance(value, list):
            if not all(isinstance(row, dict) for row in value):
                raise ResultParseError(
                    "Picodata returned a JSON array with non-object rows at result {0}".format(
                        len(results)
                    )
                )
            result.update(kind="rows", row_count=len(value), rows=value)
        elif isinstance(value, int) and not isinstance(value, bool):
            result.update(kind="affected", row_count=value)
        else:
            raise ResultParseError(
                "Unexpected JSON value of type {0} at result {1}".format(
                    type(value).__name__, len(results)
                )
            )

        results.append(result)
        position = end

    return results


def run_module():
    module = AnsibleModule(
        argument_spec={
            "sql": {"type": "str", "required": True, "no_log": True},
            "socket": {"type": "path", "required": True},
            "picodata_bin": {"type": "path"},
            "timeout": {"type": "int", "default": 60},
        },
        supports_check_mode=False,
    )

    sql = module.params["sql"]
    timeout = module.params["timeout"]
    if not sql.strip():
        module.fail_json(msg="The sql parameter must not be empty")
    if timeout <= 0:
        module.fail_json(msg="The timeout parameter must be greater than zero")

    command = [
        module.params["picodata_bin"] or "/usr/bin/picodata",
        "admin",
        "--json",
        module.params["socket"],
    ]

    # Picodata reads input through rustyline, which prints the console prompt
    # to stdout whenever TERM names an unsupported terminal (e.g. "dumb"), even
    # though stdin is not a terminal. That pollutes the machine-readable JSON.
    # The SQL is always fed via stdin here, so drop TERM to keep the output clean.
    env = dict(os.environ)
    env.pop("TERM", None)

    try:
        process = subprocess.run(
            command,
            input=sql,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        module.fail_json(
            msg="Picodata SQL execution timed out after {0} seconds".format(timeout),
            timeout=timeout,
        )
    except OSError as exc:
        module.fail_json(
            msg="Failed to execute {0}: {1}".format(command[0], exc),
            picodata_bin=command[0],
        )

    if process.returncode != 0:
        module.fail_json(
            msg=process.stderr.strip()
            or process.stdout.strip()
            or "picodata admin exited with status {0}".format(process.returncode),
            rc=process.returncode,
            stdout=process.stdout,
            stderr=process.stderr,
            socket=module.params["socket"],
        )

    try:
        results = parse_results(process.stdout)
    except ResultParseError as exc:
        module.fail_json(
            msg="Failed to parse picodata admin output: {0}".format(exc),
            stdout=process.stdout,
            stderr=process.stderr,
        )

    response = {
        "changed": any(result["kind"] == "affected" for result in results),
        "result_count": len(results),
        "results": results,
    }
    if len(results) == 1:
        result = results[0]
        if result["kind"] == "rows":
            response.update(rows=result["rows"], row_count=result["row_count"])
        elif result["kind"] == "affected":
            response["row_count"] = result["row_count"]
        else:
            response["text"] = result["text"]

    module.exit_json(**response)


def main():
    run_module()


if __name__ == "__main__":
    main()
