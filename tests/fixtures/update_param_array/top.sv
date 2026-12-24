module top (input logic ca, cb, input logic [7:0] d, output logic [7:0] q);
  mid #(.K(1)) m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
