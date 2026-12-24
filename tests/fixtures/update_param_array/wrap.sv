// Hands its own parameter on to mid.
module wrap #(parameter N = 1) (input logic ca, cb, input logic [7:0] d, output logic [7:0] q);
  mid #(.K(N)) m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
