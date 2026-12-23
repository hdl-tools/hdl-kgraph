// #443: a guarded header of module-body items; sorts before its includer.
`ifndef BODY_SVH
`define BODY_SVH
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
