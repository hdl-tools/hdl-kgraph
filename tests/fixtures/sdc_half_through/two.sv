// #523: a_q (ca) crosses into q (cb) on its own net and into z past an
// inverter, on m.
module top(input logic ca, cb, d, output logic q, z);
  logic a_q, m;
  always_ff @(posedge ca) a_q <= d;
  assign m = ~a_q;
  always_ff @(posedge cb) q <= a_q;
  always_ff @(posedge cb) z <= m;
endmodule
