// #443: includes a guarded header that sorts after it (zbody.svh).
module top(input logic ca, cb, d, output logic q);
`include "zbody.svh"
endmodule
