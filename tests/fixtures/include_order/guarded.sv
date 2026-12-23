// #443: includes a guarded header that sorts before it (body.svh).
module top(input logic ca, cb, d, output logic q);
`include "body.svh"
endmodule
