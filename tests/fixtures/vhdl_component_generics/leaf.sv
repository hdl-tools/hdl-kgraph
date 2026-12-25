module sge #(parameter N = 1) (input logic ck, d, output logic [3:0] q);
  for (genvar i = 0; i < N; i++) begin : g
    ff f (.ck(ck), .d(d), .q(q[i]));
  end
endmodule
