# provider-core 0.17.43

Host-owned container operations now admit pending CID receipts as bounded,
regular files before opening them. Missing files and nonregular receipts are
rejected without shell redirection errors or blocked FIFO reads. Canonical
container identity and stdout agreement remain separate requirements.

Unadmitted creation identifies the private engine stderr path in its retained
operation. Raw causes remain private. Admitted failures that clean up their
operation do not publish a pointer to removed evidence.

Provider runtime behavior, dependency selections and scientific execution are
unchanged.
