module top(input logic ca, cb, d, output logic q, r);
  logic a, b;
  always_ff @(posedge ca) a <= d;
`ifdef USE_MODEL
  always_ff @(posedge ca) q <= a;
  always_ff @(posedge ca) b <= d;
`else
  always_ff @(posedge cb) q <= a;
  always_ff @(posedge cb) b <= d;
`endif
  // Control: no compile has the first flop of one branch and the second of the other.
`ifndef USE_MODEL
  always_ff @(posedge cb) r <= b;
`else
  always_ff @(posedge ca) r <= b;
`endif
endmodule
