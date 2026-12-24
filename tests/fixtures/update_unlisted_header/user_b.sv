// `SYNC comes from the header that user_a.sv includes.
module top(input logic ca, input logic cb, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  `SYNC(a_q, q)
endmodule
