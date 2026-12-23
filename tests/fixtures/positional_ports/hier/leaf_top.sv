module leaf_top(input logic [15:0] x);
  leaf #(8) u_leaf [1:0] (x);
endmodule
