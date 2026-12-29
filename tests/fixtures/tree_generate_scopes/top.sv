// #826: generate scopes in the instance tree, with and without --enrich.
module leaf_a(input clk); endmodule
module leaf_b(input clk); endmodule
module mid #(parameter SEL = 0) (input clk);
  generate if (SEL) begin : A
    leaf_a u (.clk(clk));
  end else begin : B
    leaf_b u (.clk(clk));
  end endgenerate
  leaf_b u (.clk(clk));
endmodule
module top(input clk);
  genvar i;
  generate for (i = 0; i < 2; i = i + 1) begin : g
    mid #(.SEL(0)) m (.clk(clk));
  end endgenerate
endmodule
