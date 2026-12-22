// #387, the issue's design: a Quartus-form get_nets naming one element of
// an instance array (u:1:a_q) waived every element's crossing.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top #(parameter N = 3)(input logic ca, cb, input logic [N-1:0] d, output logic [N-1:0] q);
  leaf u [N-1:0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
