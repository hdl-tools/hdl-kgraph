// #538: a_q crosses ca -> cb, unless ALT is defined at the test.
`undefineall
module top(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
`ifdef ALT
  assign q = d;
`else
  always_ff @(posedge cb) q <= a_q;
`endif
endmodule
