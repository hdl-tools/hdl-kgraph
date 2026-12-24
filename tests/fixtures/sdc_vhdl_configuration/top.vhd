library ieee; use ieee.std_logic_1164.all;
entity ctop is port (ca, cb, d : in std_logic; q, r : out std_logic_vector(3 downto 0)); end;
architecture str of ctop is
  component mid_c is
    generic (n : integer := 1);
    port (ca, cb, d : in std_logic; q : out std_logic_vector(3 downto 0));
  end component;
begin
  m : mid_c generic map (n => 2) port map (ca => ca, cb => cb, d => d, q => q);
  k : mid_c generic map (n => 2) port map (ca => ca, cb => cb, d => d, q => r);
end;
