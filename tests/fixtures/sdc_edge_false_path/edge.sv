// #297: sub's x carries clk_a data into the clk_b domain (one unsynchronized
// crossing); top's x has no crossing. A set_false_path that names x only
// through -rise_to (or only through -fall_to) covers one edge: the other is
// still timed, so it waives nothing (one_edge.sdc). A -rise_to and a -fall_to
// on x together waive it like -to (both_edges.sdc).
module edge_sub (
    input  logic clk_b,
    input  logic x,
    output logic q
);
  always_ff @(posedge clk_b) q <= x;
endmodule

module edge_top (
    input  logic clk_a,
    input  logic clk_b,
    input  logic x,
    input  logic d,
    output logic q,
    output logic q2
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  edge_sub u_sub (
      .clk_b(clk_b),
      .x(a_q),
      .q(q)
  );
  always_ff @(posedge clk_b) q2 <= x;
endmodule
