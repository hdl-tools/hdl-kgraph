// #190: a 3-FF synchronizer, one register per process, the last stage
// reached through a plain continuous-assign buffer. Expect {n_flop, 3}.
module sync_3ff_top (
    input  logic clk_a,
    input  logic clk_b,
    input  logic d,
    output logic q
);
  logic a_q;
  logic r1;
  logic r2;
  logic r2_buf;
  logic r3;

  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) r1 <= a_q;
  always_ff @(posedge clk_b) r2 <= r1;
  assign r2_buf = r2;
  always_ff @(posedge clk_b) r3 <= r2_buf;

  assign q = r3 & d;  // logic after the last stage is fine
endmodule
