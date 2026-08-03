# Temporary scripts policy

This directory is only for disposable or short-lived automation:

- one-time execution code;
- ad hoc investigation and remediation;
- temporary repetitive tasks that are not part of the supported product.

Do not keep persistent workflows, pipeline stages, validation commands, or
regularly reused operational code here. Promote such code into the appropriate
`mystock` package and expose it through the supported CLI when operators need
to run it.

Delete temporary scripts when their task is complete.
