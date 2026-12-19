# provider-core 0.17.58

Providers spread Job discovery requests over time, reducing bursts when
several services poll the same API. A five-second feed interval now gives
a wait of five to six seconds. Each retry also adds up to one second in
this example, even when the server requests a longer minimum delay.

Update the provider service wheel and rebuild its image to pick up this
change. Existing deployment settings and worker protocols stay compatible.
