// #262: SDC exceptions and clocks reach only the instances their object names.
// xsub is instantiated on two capture clocks (cb, cc): its clk_b formal
// collapses, so it is expanded per instance path (#180). xsame is
// instantiated twice on the same clocks (no collapse, analysed once); xonce
// once.
module xsub(input logic clk_a, clk_b, d, output logic q);
  logic src_q;
  always_ff @(posedge clk_a) src_q <= d;
  always_ff @(posedge clk_b) q <= src_q;
endmodule

module xsame(input logic clk_a, clk_b, d, output logic q);
  logic same_q;
  always_ff @(posedge clk_a) same_q <= d;
  always_ff @(posedge clk_b) q <= same_q;
endmodule

module xonce(input logic clk_a, clk_b, d, output logic q);
  logic once_q;
  always_ff @(posedge clk_a) once_q <= d;
  always_ff @(posedge clk_b) q <= once_q;
endmodule

module xtop(input logic ca, cb, cc, d, output logic q0, q1, q2, q3, q4, q5);
  logic top_q;
  always_ff @(posedge ca) top_q <= d;
  always_ff @(posedge cb) q5 <= top_q;
  xsub u0(.clk_a(ca), .clk_b(cb), .d(d), .q(q0));
  xsub u1(.clk_a(ca), .clk_b(cc), .d(d), .q(q1));
  xonce u2(.clk_a(ca), .clk_b(cc), .d(d), .q(q2));
  xsame u3(.clk_a(ca), .clk_b(cb), .d(d), .q(q3));
  xsame u4(.clk_a(ca), .clk_b(cb), .d(d), .q(q4));
endmodule
