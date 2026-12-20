// #314: a_q (launched on ca) crosses into cb (qb) and cc (qc); z_q (ca)
// crosses into cc (qc). A set_false_path with several -from / -through /
// -to options waives only the crossings matching all of them together.
module top(input logic ca, cb, cc, d, d2, output logic qb, qc, qa);
  logic a_q, z_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) z_q <= d2;
  always_ff @(posedge ca) qa <= a_q;
  always_ff @(posedge cb) qb <= a_q;
  always_ff @(posedge cc) qc <= a_q ^ z_q;
endmodule
