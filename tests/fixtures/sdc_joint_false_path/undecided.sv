// #314: a_q (ca) is captured on cb by a process that drives qb and qb2, so
// the graph cannot tell whether the crossing ends at qb or at qb2.
module utop(input logic ca, cb, d, d2, output logic qb, qb2);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin
    qb <= a_q;
    qb2 <= d2;
  end
endmodule
