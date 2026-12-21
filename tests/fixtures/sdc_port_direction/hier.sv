// #347: a lone set_false_path -from get_ports object matching output ports.
// u_b's output port qb drives the top-level output port qb (so it shares its
// net); u_s's output port qb (another module) drives the internal net s, a
// sub-module port read as its net (#271, #294).
module sub(input logic ck, i, output logic qb);
  always_ff @(posedge ck) qb <= i;
endmodule

module side(input logic ck, i, output logic qb);
  always_ff @(posedge ck) qb <= i;
endmodule

module htop(input logic ca, cb, d, output logic qb, y, z);
  logic a_q, s;
  always_ff @(posedge ca) a_q <= d;
  sub u_b(.ck(cb), .i(a_q), .qb(qb));   // a_q -> u_b (ca -> cb)
  always_ff @(posedge ca) y <= qb;      // qb -> y (cb -> ca)
  side u_s(.ck(cb), .i(a_q), .qb(s));   // a_q -> u_s (ca -> cb)
  always_ff @(posedge ca) z <= s;       // s -> z (cb -> ca)
endmodule
