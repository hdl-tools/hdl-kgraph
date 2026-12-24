// One crossing, a_q from ca to cb, and a divided clock.
module top(input logic ca, cb, d, output logic q, dq);
  logic a_q, div;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) dq <= q;
endmodule
