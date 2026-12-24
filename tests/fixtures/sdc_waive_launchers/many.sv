// #517: more waived registers than an entry names.
module top(input logic ca, cb, d, output logic q);
  logic r0_q, r1_q, r2_q, r3_q, r4_q, r5_q, r6_q, m;
  always_ff @(posedge ca) r0_q <= d;
  always_ff @(posedge ca) r1_q <= d;
  always_ff @(posedge ca) r2_q <= d;
  always_ff @(posedge ca) r3_q <= d;
  always_ff @(posedge ca) r4_q <= d;
  always_ff @(posedge ca) r5_q <= d;
  always_ff @(posedge ca) r6_q <= d;
  assign m = r0_q ^ r1_q ^ r2_q ^ r3_q ^ r4_q ^ r5_q ^ r6_q;
  always_ff @(posedge cb) q <= m;
endmodule
