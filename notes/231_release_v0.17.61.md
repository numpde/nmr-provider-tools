# provider-core 0.17.61

On success, `make --no-print-directory packages/stage` writes the absolute
directory of the completed stage to standard output. Check the command's exit
status before using that directory. Progress and diagnostics stay on standard
error. Staging leaves tracked locks untouched.

Provider source acquisition tests now distinguish TLS negotiation failures
from interrupted HTTP responses without publishing child stderr. No provider
runtime or scientific dependency changes are required.
