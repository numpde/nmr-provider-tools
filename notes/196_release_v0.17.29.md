# provider-core 0.17.29

Provider preparation recipes retain their shared helper imports through
`hub.image_build`. The implementations remain with the artifact and complete
environment owners.

The fixed installation command now stays in its shell owner. Its Python
projection phase and temporary argument-file round trip are removed. Complete
lock verification, wheel mapping, installation layers and cleanup are unchanged.
