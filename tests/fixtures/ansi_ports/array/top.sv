// Each element of u takes two bits of x, through a and through b alike.
module leaf (input logic [1:0] a, b, output logic y);
  assign y = ^{a, b};
endmodule

module top (input logic [3:0] x, z, output logic [1:0] y);
  leaf u [1:0] (.a(x), .b(z), .y(y));
endmodule
