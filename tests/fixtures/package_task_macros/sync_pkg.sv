package sync_pkg;
  task automatic sync2(input logic d, ref logic s1, ref logic s2);
    s2 = s1; s1 = d;
  endtask
endpackage
