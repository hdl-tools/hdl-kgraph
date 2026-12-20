// #316: false paths may name a flop by its synthesized register name
// (Vivado/DC: <signal>_reg, a bus bit <signal>_reg[3]). a_q (ca) crosses
// into qb (cb) and qc (cc); z_q (ca) into qc; qb (cb) into y (ca). comb is
// not a flop.
module top(input logic ca, cb, cc, d, d2, output logic qb, qc, y, comb);
  logic [1:0] a_q;
  logic z_q;
  always_ff @(posedge ca) a_q <= {d, d2};
  always_ff @(posedge ca) z_q <= d2;
  always_ff @(posedge cb) qb <= a_q[0];
  always_ff @(posedge cc) qc <= a_q[1] ^ z_q;
  always_ff @(posedge ca) y <= qb;
  always_comb comb = d;
endmodule
