# SDK 0.17.3

The shared parallel test runner lets an owned module finish instead of killing valid integration work after five minutes. Caller cancellation still stops and joins the existing worker groups. The serial-run warning no longer recommends a Make flag that some callers do not support.

SDK test lanes exercise the runner captured with the SDK source under test. Provider and maintainer consumers continue to use their published dependency. The existing real-module regression covers completion beyond the former cutoff without a five-minute sleep, together with fixture execution, isolation, failure reporting and cancellation.

Runtime SDK library logic, scientific dependencies and container grants are unchanged.
