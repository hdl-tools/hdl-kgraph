// #528: UPF elements that are an instance of an array, or in a generate loop.
module leaf(input logic d, output logic q);
  assign q = d;
endmodule
module top(input logic [1:0] d, output logic [1:0] q, output logic [3:0] r);
  leaf u1 [1:0] (.d(d), .q(q));
  leaf u2 (.d(d[0]), .q(r[0]));
  for (genvar i = 0; i < 2; i++) begin : g
    leaf w (.d(d[i]), .q(r[i+1]));
  end
endmodule
